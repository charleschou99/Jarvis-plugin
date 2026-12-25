"""Write CLI approval artifacts only after a complete result is available."""
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import gate


def write_json_result(result, output, *, what=None, run_id=None, state=None):
    """`what` and `run_id` say which saved record the file comes from. Under a policy a person signs for exactly that.

    With `state` the journal keeps where the file went, and a record that is not in good standing is not written.
    """
    content = json.dumps(result, indent=2, ensure_ascii=True)
    if output is None:
        print(content)
        return
    gate.export(output, what, run_id)
    if state is not None and run_id:
        from . import standing
        standing.exporting(state, what, run_id, Path(output).resolve())
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                prefix=".jarvis-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content + "\n")
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
