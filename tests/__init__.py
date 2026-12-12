"""Test package marker: permite imports absolutos `from tests.X import Y`
(tanto `pytest` a secas como en CI, sin depender de que el cwd esté en
sys.path vía `python -m pytest`)."""
