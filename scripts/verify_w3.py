"""Run the maintained W2/W3 checks using the current package layout."""
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root / "tests/ui"), str(root / "server/ogk_server")]

def run_checks():
    from test_tray_dashboard_dataset import test_week2_and_week3_flow
    test_week2_and_week3_flow()

if __name__ == "__main__":
    run_checks()
