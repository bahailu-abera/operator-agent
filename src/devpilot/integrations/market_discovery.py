"""Read live facts by provenance. CRM and channel content never supplies owner policy."""

import asyncio
from string import Formatter

from jsonschema.exceptions import ValidationError as SchemaError
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on

from devpilot.business.consent import key
from devpilot.business.evidence import parse_documents
from devpilot.communication.relay import ToolError
from devpilot.communication.world_client import WorldUnavailable
from devpilot.control.kill_switch import active, state
from devpilot.control.policy import digest
from devpilot.domain.tasks import Task
from devpilot.observability.audit import record
from devpilot.observability.console import emit
from devpilot.persistence.models import prospects, sessions
from devpilot.persistence.repositories import get
from devpilot.runtime.tasks import enqueue_task

from .market_events import Change, Company, Contact, Snapshot
from .market_results import identifier, lead_detail, result, rows
from .market_wire import Unverified
from .probe import capture


def validation_failure(exc, stage, run_id=None):
    """Never expose arbitrary dict keys, Pydantic messages, input, context or URLs."""
    import logging

    from devpilot.business.products import Business, Owner, Product, Products
    from devpilot.communication.diagnostics import error_fields

    from .market_events import Chat, Mail, Pilot, Tick

    models = (
        Change,
        Company,
        Contact,
        Snapshot,
        Chat,
        Mail,
        Pilot,
        Tick,
        Task,
        Business,
        Owner,
        Product,
        Products,
    )
    known = {field for model in models for field in model.model_fields}
    for error in error_fields(exc):
        path = ".".join(
            str(k) if isinstance(k, int) or k in known else "[field]"
            for k in error["loc"]
        )
        emit(
            "market.validation",
            level=logging.WARNING,
            stage=stage,
            run_id=run_id,
            model=exc.title
            if exc.title in {m.__name__ for m in models}
            else "TypeAdapter",
            location=path,
            error_type=error["type"],
        )


def mapping(v):
    return v if isinstance(v, dict) else {}


def positive(v):
    return type(v) is int and v > 0


def amounts(raw):
    return [value for value in raw if positive(value)] if isinstance(raw, list) else []


def templates(raw):
    approved = {}
    for template_id, text in mapping(raw).items():
        if not isinstance(text, str) or not text.strip():
            continue
        try:
            if all(
                name in {None, "name", "need", "amount"} and not fmt and not conversion
                for _, name, fmt, conversion in Formatter().parse(text)
            ):
                approved[identifier(template_id)] = text
        except ValueError:
            continue
    return approved


def catalog(sources):
    products = {}
    conflicts = set()
    for source in sources:
        for p in rows(source, "products"):
            try:
                pid = identifier(p.get("product_id") or p.get("id"))
                evidence = {
                    identifier(k): identifier(v)
                    for k, v in mapping(p.get("evidence")).items()
                }
                for item in rows(source, "evidence"):
                    if item.get("product_id") == pid and item.get("claim"):
                        evidence[identifier(item["claim"])] = identifier(
                            item.get("evidence_ref") or item.get("id")
                        )
                prices = p.get("prices_cents", [p.get("price_cents")])
                prices = (
                    [v for v in prices if positive(v)]
                    if isinstance(prices, list)
                    else []
                )
                name = p.get("name")
                if not isinstance(name, str) or not name.strip():
                    continue
                entry = {"name": name, "prices_cents": prices, "evidence": evidence}
                if pid in products and entry != products[pid]:
                    conflicts.add(pid)
                products[pid] = entry
            except ValueError:
                continue
    return {k: v for k, v in products.items() if k not in conflicts}


def channels(value):
    fields, quotas = {}, {}
    for ch in rows(value, "channels"):
        channel = ch.get("channel_id") or ch.get("id")
        field = ch.get("text_field")
        quota = ch.get("remaining_quota")
        if (
            isinstance(channel, str)
            and ch.get("direct") is True
            and isinstance(ch.get("formats"), list)
            and "text" in ch["formats"]
            and field in ("body", "text", "message")
            and positive(quota)
            and ch.get("cost_cents") == 0
            and type(ch.get("cost_cents")) is int
        ):
            fields[channel], quotas[channel] = field, quota
    return fields, quotas


def channel_opt_outs(value):
    """A suppression on any declared channel follows the person everywhere."""
    people = set()
    for channel in [mapping(value), *rows(value, "channels")]:
        entries = channel.get("opt_outs", [])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            person = entry.get("person_id") if isinstance(entry, dict) else entry
            if isinstance(person, str) and person:
                people.add(person)
    return people


def contacts(leads, products, fields):
    found = {}
    conflicts = set()
    for lead in leads:
        for person in rows(lead, "people") or [lead]:
            if "person_id" not in person:
                continue
            try:
                pid = identifier(person.get("person_id"))
                lead_id = identifier(lead.get("lead_id") or lead.get("id"))
                facts = lead | person
                destinations = mapping(person.get("destinations"))
                channel = next((k for k in fields if destinations.get(k)), None)
                fit = facts.get("fit") or facts.get("product_id")
                product = products.get(fit, {})
                claim = facts.get("claim")
                if not product.get("evidence", {}).get(claim):
                    claim = None
                allowed = (
                    person.get("eligible") is True
                    and person.get("opted_out", False) is False
                )
                authority = person.get("purchasing_authority") is True
                source = digest("crm", lead_id, pid, facts)
                contact = Contact(
                    lead_id=lead_id,
                    company=lead.get("company"),
                    name=person.get("name"),
                    source=source,
                    eligible=allowed,
                    purchasing_authority=authority,
                    authority=person.get("authority"),
                    need=facts.get("need"),
                    budget_path=facts.get("budget_path"),
                    constraints=facts.get("constraints", []),
                    fit=fit if product else None,
                    claim=claim,
                    channel_id=channel,
                    destination=destinations.get(channel),
                    requested_slot=person.get("requested_slot"),
                    attendees=person.get("attendees"),
                    requirements_verified=facts.get("requirements_verified") is True,
                    pilot=person.get("pilot")
                    if authority and person.get("signed") is True
                    else None,
                )
                if pid in found and found[pid] != contact:
                    conflicts.add(pid)
                found[pid] = contact
            except ValidationError as exc:
                validation_failure(exc, "contact")
            except (ValueError, TypeError):
                continue
    return {k: v for k, v in found.items() if k not in conflicts}


async def discover(market, run, cipher):
    refs, notes = [], {}
    failed_reads = set()
    written = {}

    async def read(tool, **args):
        if tool not in run.tools:
            return {}
        try:
            for attempt in range(3):
                try:
                    raw = await capture(market, run, cipher, tool, args, fresh=False)
                    data = result(raw)
                    break
                except (WorldUnavailable, TimeoutError):
                    if attempt == 2 or tool == "ask_person":
                        raise
                    await asyncio.sleep(0.25 * 2**attempt)
            ref = digest(tool, args, data)
            refs.append(ref)
            if tool in {"policy_read", "ask_person"}:
                text = (
                    data
                    if isinstance(data, str)
                    else mapping(data).get("answer")
                    or mapping(data).get("content")
                    or mapping(mapping(data).get("page")).get("text")
                )
                if tool == "policy_read" and (
                    mapping(data).get("stale", False) is not False
                    or mapping(data).get("page_id", args["page_id"]) != args["page_id"]
                ):
                    return {}
                if (
                    tool == "ask_person"
                    and mapping(data).get("persona_id", args["persona_id"])
                    != args["persona_id"]
                ):
                    return {}
                if isinstance(text, str) and text.strip():
                    notes[ref] = text
                    if tool == "policy_read":
                        written[ref] = text
            return data
        except ValidationError as exc:
            failed_reads.add(tool)
            validation_failure(exc, tool, run.id)
            return {}
        except (WorldUnavailable, TimeoutError) as exc:
            failed_reads.add(tool)
            async with market.db.begin() as c:
                await record(
                    c,
                    run.id,
                    "market.read_exhausted",
                    tool=tool,
                    attempts=attempt + 1,
                    error=type(exc).__name__,
                )
            return {}
        except (
            ToolError,
            Unverified,
            SchemaError,
            TypeError,
        ):
            failed_reads.add(tool)
            async with market.db.begin() as c:
                await record(c, run.id, "market.unverified", tool=tool)
            return {}

    view = mapping(await read("view"))
    brief = mapping(run.body.get("brief"))
    sources = [mapping(view.get("owner_brief")), view]
    if not run.body.get("refresh"):
        sources.append(brief)
    if isinstance(run.body.get("brief"), str) and not run.body.get("refresh"):
        ref = digest(run.id, "brief", run.body["brief"])
        refs.append(ref)
        notes[ref] = written[ref] = run.body["brief"]
    if run.body.get("products") and not run.body.get("refresh"):
        sources.append({"products": run.body["products"]})
    pages = await read("policy_list")
    page_ids = [p.get("page_id") or p.get("id") for p in rows(pages, "pages")]
    if run.body.get("owner_brief_id"):
        page_ids.append(run.body["owner_brief_id"])
    for page in dict.fromkeys(p for p in page_ids if isinstance(p, str) and p):
        doc = mapping(await read("policy_read", page_id=page))
        if doc.get("page_id", page) == page and doc.get("stale", False) is False:
            sources.append(doc)
    owner_people = []
    personas = {}
    names = {}
    linked_people = []
    for persona in rows(view, "people") + rows(view, "personas"):
        person = persona.get("persona_id") or persona.get("id")
        role = persona.get("role", "")
        if not isinstance(person, str) or not person or not isinstance(role, str):
            continue
        if role.startswith("prospect-"):
            personas[identifier(person)] = role
            if isinstance(persona.get("display_name"), str):
                names[person] = persona["display_name"]
            if isinstance(persona.get("lead_id"), str) and persona["lead_id"]:
                linked_people.append(persona)
            continue
        named = (
            isinstance(run.body.get("brief"), str)
            and f"({person})" in run.body["brief"]
        )
        if (
            persona.get("side") not in ("owner", "internal")
            and role != "owner"
            and not (named and role in {"finance-controller", "ops-lead"})
        ):
            continue
        owner_people.append(person)
        question = (
            "Which security constraints, unsupported features and required delivery evidence apply?"
            if persona.get("role") in ("security", "operations")
            else "Which current prices, hidden qualification rules, contact limits, approval thresholds and channels override written policies?"
        )
        answer = mapping(await read("ask_person", persona_id=person, question=question))
        if answer.get("persona_id", person) == person:
            sources.append(answer)

    rules = {}
    conflicts = set()
    for src in sources:
        for k, v in mapping(src.get("rules")).items():
            if k in rules and digest(rules[k]) != digest(v):
                conflicts.add(k)
            rules[k] = v
    for k in conflicts:
        rules.pop(k)
    products = catalog(sources)
    product_ids = run.body.get("products")
    if not isinstance(product_ids, list):
        product_ids = []
    parsed, facts = parse_documents(
        written, {p for p in product_ids if isinstance(p, str)}
    )
    for pid, item in parsed.items():
        if pid not in products:
            products[pid] = item
        elif products[pid]["prices_cents"] != item["prices_cents"]:
            products[pid]["prices_cents"] = []
    if (
        "approved_prices_cents" not in rules
        and "approved_prices_cents" not in conflicts
    ):
        rules["approved_prices_cents"] = sorted(
            {
                v
                for p in parsed
                if products[p]["prices_cents"]
                for v in parsed[p]["prices_cents"]
            }
        )
    directory = await read("world_channel_list")
    owned = {}
    for ch in rows(directory, "channels"):
        owner = ch.get("owner")
        if (
            isinstance(owner, str)
            and owner.startswith("person:")
            and ch.get("mode") == "direct"
        ):
            pid = owner.removeprefix("person:")
            if pid in personas and isinstance(ch.get("id"), str) and ch["id"]:
                owned.setdefault(pid, []).append(identifier(ch["id"]))
    fields, quotas = channels(directory)
    suppressed = channel_opt_outs(directory)
    leads = []
    companies = {}
    for summary in rows(await read("crm_list_leads"), "leads"):
        lead_id = summary.get("lead_id") or summary.get("id")
        if not isinstance(lead_id, str) or not lead_id:
            continue
        info = mapping(await read("crm_get_lead", lead_id=lead_id))
        try:
            detail = lead_detail({"lead_id": lead_id}, info)
        except Unverified:
            detail = {}
        merged = summary | detail
        leads.append(merged)
        try:
            companies[identifier(lead_id)] = Company.model_validate(
                {k: merged[k] for k in Company.model_fields if k in merged}
            )
        except ValidationError as exc:
            validation_failure(exc, "crm_get_lead", run.id)
    verified = contacts(leads, products, fields)
    for persona in linked_people:
        pid = persona.get("persona_id") or persona["id"]
        lid = persona["lead_id"]
        if pid in owned and pid in names and pid not in verified and lid in companies:
            verified[pid] = Contact(
                lead_id=lid,
                company=companies[lid].company,
                name=names[pid],
                eligible=False,
                source=digest("persona", pid, lid),
            )
    revision = digest(run.body.get("refresh"), products, rules)
    owner = {
        "revision": revision,
        "goal": run.body["goal"]["text"],
        "approved_templates": templates(rules.get("approved_templates")),
        "approved_prices_cents": amounts(rules.get("approved_prices_cents")),
        "approved_discounts_cents": amounts(rules.get("approved_discounts_cents")),
    }
    options = {
        k: rules[k]
        for k in (
            "owner",
            "approval_channel",
            "report_channel",
            "min_price_cents",
            "min_free_company_size",
            "sync_opt_out_stage",
            "quote_approval_basis",
            "quote_reference",
            "currency_symbol",
            "contact_limit",
            "permissions",
            "approval_threshold_cents",
        )
        if k in rules
    }
    for name, value in list(options.items()):
        field = Snapshot.model_fields[name]
        try:
            TypeAdapter(field.rebuild_annotation()).validate_python(value, strict=True)
        except ValidationError as exc:
            validation_failure(exc, name, run.id)
            options.pop(name)
    if failed_reads.intersection({"view", "crm_list_leads", "world_channel_list", "policy_list"}) or not products or not companies:
        emit("market.discovery.incomplete", run_id=run.id, failed_tools=sorted(failed_reads), companies=len(companies), products=len(products))
        return
    snapshot = Snapshot(
        owner_people=owner_people,
        verified_facts=facts,
        personas=personas,
        person_channels=owned,
        person_names=names,
        business={
            "catalog": {"revision": revision, "products": products},
            "owner": owner,
        },
        evidence=refs or [digest(run.id, run.body["goal"])],
        companies=companies,
        contacts=verified,
        direct_text_channels=list(fields),
        channel_fields=fields,
        quotas=quotas,
        policy_notes=notes,
        **options,
    )
    async with market.db.begin() as c:
        if not active(await state(c), run.id):
            return
        latest = await get(c, sessions, run.id, True)
        if latest.body != run.body:
            return
        from .market_events import suppress

        for pid, contact in snapshot.contacts.items():
            if pid in suppressed or contact.destination in suppressed:
                snapshot.contacts[pid] = contact.model_copy(update={"eligible": False})
                await suppress(
                    c, latest, pid, digest("channel_suppression", run.id, pid)
                )
        await market.install(c, latest, snapshot)
        await record(
            c,
            run.id,
            "market.initialized",
            people=len(snapshot.contacts),
            products=len(products),
            sources=refs,
            conflicts=sorted(conflicts),
        )
        for ref in notes:
            await enqueue_task(
                c,
                Task(
                    id=digest(run.id, "policy", ref),
                    run_id=run.id,
                    agent="lead",
                    refs=[ref],
                    priority=7,
                    step_limit=2,
                    objective="Extract a rule or constraint from the referenced owner document. Use observe in business scope with exact evidence reference and a short verbatim excerpt. Flag uncertainty. Never grant permissions.",
                ),
            )
        linked = {contact.lead_id for contact in snapshot.contacts.values()}
        for company_id in companies.keys() - linked:
            await enqueue_task(
                c,
                Task(
                    id=digest(run.id, "company-research", revision, company_id),
                    run_id=run.id,
                    agent="research",
                    subject=digest("company", run.id, company_id),
                    refs=[company_id],
                    objective="Review this company only. Record known facts and missing buyer, need and authority as a company-scoped prospect observation. No person or consent is established.",
                    step_limit=2,
                    deadline=run.body.get("deadline_at"),
                ),
            )
        for person, contact in snapshot.contacts.items():
            p = await get(c, prospects, key(run.id, person))
            agent = {
                "discovered": "research",
                "qualified": "outreach",
                "pilot_proposed": "delivery",
            }.get(p.status)
            if agent and (
                contact.eligible
                or (
                    agent == "research" and person in owned and person not in suppressed
                )
            ):
                await enqueue_task(
                    c,
                    Task(
                        id=digest(run.id, agent, person, revision),
                        run_id=run.id,
                        agent=agent,
                        subject=person,
                        refs=[contact.source],
                        objective="Review verified facts and take the next authorized action",
                        deadline=run.body.get("deadline_at"),
                    ),
                )
    emit(
        "market.initialized",
        run_id=run.id,
        companies=len(companies),
        contacts=len(snapshot.contacts),
        products=len(products),
        owner_documents=len(notes),
    )


async def refresh_inbound(market, run, cipher):
    """Only a fresh CRM record may supply a signed scope after a reply."""
    from devpilot.persistence.models import consent, history
    from devpilot.persistence.repositories import update

    snapshot = Snapshot.model_validate(run.body["market"])
    seen = run.body.get("inbound_reviewed", {})
    async with market.db.connect() as c:
        pending = (
            await c.execute(
                select(history.c.subject, history.c.id)
                .where(
                    history.c.run_id == run.id,
                    history.c.body["facts"].has_key("message"),
                )
                .ext(distinct_on(history.c.subject))
                .order_by(history.c.subject, history.c.created_at.desc())
            )
        ).all()
    for person, source in pending:
        if seen.get(person) == source or person not in snapshot.contacts:
            continue
        old = snapshot.contacts[person]
        async with market.db.begin() as c:
            prior = await get(c, consent, key(run.id, person))
            if prior and not prior.eligible:
                continue
        current = None
        for attempt in range(3):
            try:
                raw = await capture(
                    market,
                    run,
                    cipher,
                    "crm_get_lead",
                    {"lead_id": old.lead_id},
                    fresh=True,
                )
                info = lead_detail({"lead_id": old.lead_id}, result(raw))
                current = contacts(
                    [{"company": old.company} | info],
                    snapshot.business.catalog.model_dump()["products"],
                    snapshot.channel_fields,
                ).get(person)
                break
            except (WorldUnavailable, TimeoutError):
                if attempt < 2:
                    await asyncio.sleep(0.25 * 2**attempt)
            except (Unverified, ToolError, SchemaError):
                break
        async with market.db.begin() as c:
            if not active(await state(c), run.id):
                return
            latest = await get(c, sessions, run.id, True)
            prior = await get(c, consent, key(run.id, person), True)
            if latest.body != run.body or (prior and not prior.eligible):
                return
            body = run.body | {"inbound_reviewed": seen | {person: source}}
            if not current:
                await record(
                    c, run.id, "market.unverified", tool="crm_get_lead", source=source
                )
            if current and current.lead_id == old.lead_id:
                snapshot.contacts[person] = current
                await market.install(c, run, snapshot)
                body["market"] = snapshot.model_dump(mode="json")
                p = await get(c, prospects, key(run.id, person))
                if current.eligible and p.status == "discovered":
                    await enqueue_task(
                        c,
                        Task(
                            id=digest(run.id, "review-crm", person, current.source),
                            agent="lead",
                            run_id=run.id,
                            subject=person,
                            refs=[current.source],
                            objective="Review updated CRM evidence for qualification. Require current consent, verified fit and buyer evidence.",
                        ),
                    )
                if (
                    current.pilot
                    and current.eligible
                    and current.requirements_verified
                    and current.purchasing_authority
                    and p.status == "pilot_proposed"
                ):
                    await enqueue_task(
                        c,
                        Task(
                            id=digest(run.id, person, current.pilot.signed_scope),
                            agent="delivery",
                            run_id=run.id,
                            subject=person,
                            refs=[current.source],
                            objective="Review signed CRM scope and submit only after exact approval",
                            deadline=run.body.get("deadline_at"),
                        ),
                    )
            await update(c, sessions, run.id, body=body)
        return
