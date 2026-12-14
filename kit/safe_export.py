"""Keep SDK public-key routing metadata out of stored observations.

Imported only while emitting a Langfuse trace, not by the plugin runtime.
"""
import base64
import os

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.util.instrumentation import InstrumentationScope


class CredentialSafeExporter(SpanExporter):
    def __init__(self, exporter, on_failure=lambda: None):
        self.exporter = exporter
        self.on_failure = on_failure

    def export(self, spans):
        cleaned = []
        for span in spans:
            scope = span.instrumentation_scope
            if scope and "public_key" in (scope.attributes or {}):
                scope = InstrumentationScope(scope.name, scope.version, scope.schema_url,
                                             {k:v for k,v in scope.attributes.items() if k != "public_key"})
            cleaned.append(ReadableSpan(name=span.name, context=span.context, parent=span.parent,
                                        resource=span.resource, attributes=span.attributes, events=span.events,
                                        links=span.links, kind=span.kind, status=span.status,
                                        start_time=span.start_time, end_time=span.end_time, instrumentation_scope=scope))
        try:
            result = self.exporter.export(cleaned)
        except Exception:
            self.on_failure()
            return SpanExportResult.FAILURE
        if result != SpanExportResult.SUCCESS:
            self.on_failure()
        return result

    def shutdown(self):
        return self.exporter.shutdown()

    def force_flush(self, timeout_millis=30000):
        return self.exporter.force_flush(timeout_millis)


def make_exporter(on_failure, *, public_key=None, secret_key=None, base_url=None):
    # Credentials are transport authentication only, never observation content.
    public_key = public_key or os.environ["LANGFUSE_PUBLIC_KEY"]
    secret_key = secret_key or os.environ["LANGFUSE_SECRET_KEY"]
    base_url = base_url or os.environ["LANGFUSE_BASE_URL"]
    auth = base64.b64encode((public_key + ":" + secret_key).encode()).decode()
    delegate = OTLPSpanExporter(endpoint=base_url.rstrip("/") + "/api/public/otel/v1/traces",
                               headers={"Authorization":"Basic " + auth, "x-langfuse-ingestion-version":"4"}, timeout=8)
    return CredentialSafeExporter(delegate, on_failure)
