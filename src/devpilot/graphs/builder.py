from langgraph.graph import END, START, StateGraph

from .nodes import Nodes
from .state import State


def build(gateway, provider, checkpointer):
    n = Nodes(gateway, provider)
    g = StateGraph(State)
    for name in (
        "load",
        "assemble",
        "propose",
        "validate",
        "evaluate",
        "approval",
        "pause",
        "execute",
        "block",
        "record",
        "finish",
    ):
        g.add_node(
            name,
            getattr(n, {"assemble": "context", "evaluate": "policy"}.get(name, name)),
        )
    for a, b in [
        (START, "load"),
        ("load", "assemble"),
        ("assemble", "propose"),
        ("validate", "evaluate"),
        ("approval", "pause"),
        ("pause", "evaluate"),
        ("execute", "record"),
        ("block", "record"),
        ("finish", END),
    ]:
        g.add_edge(a, b)
    g.add_conditional_edges(
        "propose", lambda s: "validate" if s["proposal"] else "finish"
    )
    g.add_conditional_edges(
        "evaluate",
        lambda s: s["policy"]["tier"],
        {"ACT": "execute", "TELL": "execute", "WAIT": "approval", "NEVER": "block"},
    )
    g.add_conditional_edges("record", lambda s: "assemble" if s["again"] else END)
    return g.compile(checkpointer=checkpointer)
