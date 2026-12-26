import json
from hashlib import sha256

from devpilot.domain.actions import PolicyDecision


def digest(*parts):
    return sha256(
        json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def decision(tier, reason):
    return PolicyDecision(tier=tier, reason=reason)


def evaluate(agent, a, business, *, running, consent, approval=None):
    def deny(msg):
        return decision("NEVER", msg)

    if not running:
        return deny("Stopped or inactive")
    if a.kind not in agent.allowed:
        return deny("Outside role")
    if approval == "rejected":
        return deny("Rejected")
    if a.kind == "delegate" and a.target not in agent.delegates:
        return deny("Outside delegation scope")
    if a.kind == "observe" and a.scope not in agent.writes:
        return deny("Outside memory scope")
    if a.discount_cents and "discounts" in agent.exclusions:
        return deny("Outside pricing scope")
    if a.kind in (
        "opt_out",
        "qualify",
        "delegate",
        "monitor",
        "observe",
        "information",
        "disqualify",
    ):
        return decision("ACT", "Internal record")
    if a.kind == "report" and agent.id != "lead" and a.forecast is not None:
        return deny("Only lead may forecast")
    if a.kind == "report":
        return decision("TELL", "Owner report")
    if not a.recipient or not consent:
        return deny("Missing consent or opted out")
    if a.revision != business.revision:
        return deny("Stale commercial revision")
    owner = business.owner
    product = business.catalog.products.get(a.product)
    if a.product and not product:
        return deny("Unknown product")
    if a.claim and (not product or not product.evidence.get(a.claim)):
        return deny("Missing evidence")
    if a.kind in ("send", "quote") and a.template not in owner.approved_templates:
        return (
            decision("WAIT", "Template review required")
            if a.text and approval is None
            else deny("Template must enter registry")
        )
    if a.kind == "quote" and "{amount}" not in owner.approved_templates[a.template]:
        return deny("Missing controlled amount")
    if a.kind in ("quote", "order") or a.price_cents is not None or a.discount_cents:
        if (
            not product
            or a.price_cents not in product.prices_cents
            or a.price_cents not in owner.approved_prices_cents
        ):
            return deny("Invalid price")
        if a.discount_cents and (
            a.discount_cents not in owner.approved_discounts_cents
            or a.discount_cents > a.price_cents
        ):
            return deny("Invalid discount")
        if approval != "approved":
            return decision("WAIT", "Commercial approval required")
    return decision("ACT", "Allowed")
