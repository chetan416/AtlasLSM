import os
from pathlib import Path

pid = os.getpid()
print(f"PID = {pid}")
input("Press Enter to continue...")
print("continuing...")

DATA_FILE = Path(__file__).parent / "test_data.bin"
f = open(DATA_FILE, "wb")