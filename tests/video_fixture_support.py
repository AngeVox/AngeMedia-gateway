"""Small FFmpeg-generated silent color clips. No runtime codec dependency."""
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[1]
MP4 = (_ROOT / "scripts/angemedia_gateway/services/fixtures/queue-smoke.mp4").read_bytes()
WEBM = (_ROOT / "tests/fixtures/tiny.webm").read_bytes()
