import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

# Set but empty, so neither the shell nor a local .env can turn the catalyst line on: tests never call Exa.
os.environ["EXA_API_KEY"] = ""
