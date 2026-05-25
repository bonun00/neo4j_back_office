"""환경설정 로드. .env 파일과 OS 환경변수를 읽는다."""
import os

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass


def get(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


NEO4J_URI = get("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = get("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = get("NEO4J_PASSWORD", "password123")

GEMINI_API_KEY = get("GEMINI_API_KEY", "")
GEMINI_MODEL = get("GEMINI_MODEL", "gemini-2.0-flash")

DART_API_KEY = get("DART_API_KEY", "")
