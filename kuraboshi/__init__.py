"""Kuraboshi server core."""
from pathlib import Path

# Written when a version is built: the two numbers in the VERSION file, then the build number.
_file = Path(__file__).with_name("version.txt")
__version__ = _file.read_text().strip() if _file.exists() else "0.4.0"
