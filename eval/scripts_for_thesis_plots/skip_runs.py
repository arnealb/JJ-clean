"""Shared filter for thesis plot scripts.

These 2 MLflow runs are tc00_smartsales_simple duplicates that must be excluded
from all thesis analysis. The thesis dataset is n=122 (keeping only score=4 run).

Import with: sys.path.insert(0, str(Path(__file__).parent)) or use the full path.
"""

# Run IDs to exclude (tc00_smartsales_simple: score=1 and score=5)
SKIP_RUN_IDS = {
    "4e77b1db9b834b099c2b7f4ff18d74ae",  # score=1
    "b69eb9402955414fb2aab94e0c80bd8f",  # score=5
}
