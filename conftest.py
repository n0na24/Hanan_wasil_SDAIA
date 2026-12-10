import os
import sys
from pathlib import Path

os.environ["LLM_PROVIDER"] = "scripted"
os.environ["LLM_MODEL"] = "scripted-stand-in"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import student_service  # noqa: E402,F401  (puts the course labs on sys.path before the tests import darb/wasil)
