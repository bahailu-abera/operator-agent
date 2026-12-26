import yaml

from devpilot.domain.agents import AgentDefinition
from devpilot.models.config import Config
from devpilot.settings import ROOT


def read(path):
    return yaml.safe_load(path.read_text())


class Registry:
    def __init__(self, root=ROOT):
        self.root = root
        config = root / "config"
        self.models = Config.load(read(config / "models.yaml"))
        self.settings = read(config / "settings.yaml")
        if (
            self.settings["test_mode"] is not True
            or self.settings["heartbeat_seconds"] <= 0
        ):
            raise ValueError("Only sandbox operation supported")
        self.agents = {}
        self.prompts = {}
        for path in (config / "agents").glob("*.yaml"):
            agent = AgentDefinition.model_validate(read(path))
            if (
                path.stem != agent.id
                or agent.instructions != agent.id + ".md"
                or agent.model not in self.models.groups
                or set(agent.sources) & set(agent.exclusions)
                or "credentials" not in agent.exclusions
            ):
                raise ValueError(path.name)
            prompt = (root / "prompts" / agent.instructions).read_text().strip()
            if not prompt or len(prompt) >= agent.budget:
                raise ValueError("invalid prompt")
            if set(agent.model_preferences) - self.models.deployments.keys():
                raise ValueError("Unknown preferred deployment for " + agent.id)
            self.agents[agent.id] = agent
            self.prompts[agent.id] = prompt
        if set(self.agents) != {
            "lead",
            "research",
            "outreach",
            "conversation",
            "delivery",
        }:
            raise ValueError("incomplete registry")
