"""One trace per factory invocation. Langfuse emission loads only when tracing is enabled."""
from contextlib import ExitStack

from . import configuration, gate
from .model import messages
from .store import clean, digest


class Trace:
    def __init__(self, factory, action, config, mode):
        self.config = config
        self.mode = mode
        self.root = None
        self.stack = ExitStack()
        self.info = {"factory": factory, "name": config["trace_name"] + "." + action,
                     "environment": config["environment"], "tags": config["tags"],
                     "credentials_prefix": config["credentials_prefix"], "status": "off", "generations": []}

    def failed(self):
        self.info["status"] = "error"

    def start(self, run_id, payload, parent):
        if self.mode == "off":
            return
        gate.unavailable("boundary:write_external_trace")
        from .trace_tools import begin
        begin(self, run_id, payload, parent)

    def generate(self, provider, stage, prompt, payload, schema):
        request = messages(prompt, payload, schema)
        spec = {"name": stage, "model": provider.model, "prompt_hash": digest(prompt), "input": clean(request)}
        self.info["generations"].append(spec)
        span = None
        if self.root:
            from .trace_tools import close_generation, open_generation
            span = open_generation(self, stage, provider, spec)
        try:
            value = provider.complete(stage, prompt, payload, schema)
            spec["output"] = clean(value)
            return value
        finally:
            spec["usage"] = getattr(provider, "last_usage", {})
            if span:
                close_generation(self, span, spec)

    def configured(self, found):
        """Keep the fingerprint of the model configuration with this run."""
        self.info["configuration"] = configuration.receipt(found)
        return self.info["configuration"]

    def finish(self, output, checks, status):
        if self.root:
            from .trace_tools import finish_trace
            finish_trace(self, output, checks, status)
        self.stack.close()
