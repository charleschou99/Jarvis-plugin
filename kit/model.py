import json
import urllib.error
import urllib.parse
import urllib.request

from .store import clean


class ProviderError(Exception):
    """Safe message only: never a response body, header, or key."""


def messages(system, payload, schema):
    return [{"role": "system", "content": system + "\nReturn JSON using this schema:\n" + json.dumps(schema)},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]


def normalize_url(url):
    cleaned = (url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.query or parsed.fragment:
        raise ValueError("Model provider URL must be an http or https URL.")
    if not cleaned.endswith("/chat/completions"):
        cleaned += "/chat/completions"
    return cleaned


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The policy names one host. A redirect would send the request, with its key, to another."""

    def redirect_request(self, *args):
        return None


class ModelProvider:
    # Everything sent besides the model and the messages. The configuration fingerprint reads it.
    SETTINGS = {"stream": False, "max_tokens": 6000, "response_format": {"type": "json_object"}}

    def __init__(self, key, model, url="https://api.openai.com/v1/chat/completions", opener=None):
        self._key = (key or "").strip()
        self.model = model
        self.url = normalize_url(url)
        self._opener = opener or urllib.request.urlopen
        self.served = []  # The model names the provider put in its answers.

    def complete(self, stage, system, payload, schema):
        self.last_usage = {}
        from . import gate
        gate.provider(self.url)
        opener = self._opener
        if gate.governed() and opener is urllib.request.urlopen:
            opener = urllib.request.build_opener(_NoRedirect).open
        body = {"model": self.model, "messages": messages(system, payload, schema), **self.SETTINGS}
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        request = urllib.request.Request(self.url, data=json.dumps(body).encode("utf-8"), method="POST",
                                         headers=headers)
        try:
            with opener(request, timeout=90) as response:
                result = json.load(response)
                if isinstance(result.get("model"), str):
                    self.served.append(result["model"])
                choice = result["choices"][0]
                usage = result.get('usage') or {}
                self.last_usage = {target: usage[source] for source, target in
                                   (('prompt_tokens', 'input'), ('completion_tokens', 'output'), ('total_tokens', 'total'))
                                   if isinstance(usage.get(source), int) and usage[source] >= 0}
            if choice["finish_reason"] != "stop":
                raise ProviderError(f"Model {stage} response incomplete ({choice['finish_reason']}); no automatic retry.")
            output = json.loads(choice["message"]["content"])
        except ProviderError:
            raise
        except urllib.error.HTTPError as exc:
            raise ProviderError(f"Model HTTP {exc.code} during {stage}; no automatic retry.") from None
        except OSError:
            raise ProviderError(f"Model connection failed during {stage}; no mock fallback.") from None
        except (ValueError, KeyError, IndexError, TypeError):
            raise ProviderError(f"Model returned malformed JSON during {stage}.") from None
        if not isinstance(output, dict):
            raise ProviderError(f"Model {stage} output is not a JSON object.")
        return clean(output)
