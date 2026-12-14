import subprocess
import sys
import time
from pathlib import Path

GENERATORS_DIR = Path(__file__).resolve().parent

# la dépendance doit être respecrée : chaque script lit les CSV produits par les précédents.
STEPS = [
    "master_data/generate_master_data.py",
    "order_management_system/generate_orders.py",
    "warehouse_management_system/generate_wms.py",
    "transportation_management_system/generate_shipments.py",
    "finance_system/generate_finance.py",
]


def main():
    start = time.time()
    for step in STEPS:
        print(f"▶ {step}")
        subprocess.run([sys.executable, str(GENERATORS_DIR / step)], check=True)
    print(f"✔ {len(STEPS)} generators done in {time.time() - start:.1f}s")


if __name__ == "__main__":
    main()