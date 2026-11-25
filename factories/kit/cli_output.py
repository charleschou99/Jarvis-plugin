"""Write CLI approval artifacts only after a complete result is available."""
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_json_result(result, output):
    content = json.dumps(result, indent=2, ensure_ascii=True)
    if output is None:
        print(content)
        return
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
