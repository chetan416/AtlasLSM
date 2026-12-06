import os
import sys
import time

FILENAME = "test_data.bin"
N_RECORDS = 10
RECORD_SIZE = 20         # bytes per record
PAUSE = 2                 # seconds between records
VALID_VARIANTS = ("buffered", "flush", "unbuffered", "big")


def make_record(i):
    label = f"REC-{i:02d}:".encode("ascii")
    padding = RECORD_SIZE - len(label) - 1
    return (label + (b"." * max(0, padding)) + b"\n")[:RECORD_SIZE]


def run(variant):
    buffering = 0 if variant == "unbuffered" else -1
    f = open(FILENAME, "wb", buffering=buffering)

    if variant == "big":
        big_record = b"BIG-RECORD:".ljust(10_000 - 1, b"X") + b"\n"
        f.write(big_record)
        time.sleep(PAUSE)
    else:
        for i in range(N_RECORDS):
            f.write(make_record(i))
            if variant == "flush":
                f.flush()
            time.sleep(PAUSE)

    print("about to flush", flush=True)
    f.flush()
    time.sleep(15)

    print("about to close", flush=True)
    f.close()


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in VALID_VARIANTS:
        print(f"Usage: {sys.argv[0]} <{'|'.join(VALID_VARIANTS)}>", file=sys.stderr)
        sys.exit(1)

    print("PID:", os.getpid(), flush=True)
    input("Attach fs_usage now, then press Enter...")
    run(sys.argv[1])