# Lab 0: What really happens when Python writes a file

> **Goal:** What actually happens between a program's write() and the data being safe on disk, and what does each layer cost?

**Setup:** macOS Golden Gate 27.2, Chip: M4, File system: APFS, Python 3.12.1

**Method:** A *program* is the code on disk. When it starts running, the OS creates a *process* from it and gives that process a unique **PID**. The lab script (`trace_writes.py <variant>`) prints its PID and pauses at `input()`. While it is paused I attach `fs_usage` to that PID, press Enter, and the trace records every file-system system call the process makes.

`sudo fs_usage -w -f filesys <PID>`

Note: the number after `Python.` in the trace (for example `.269095`) is a **thread ID**, not the PID.

> A syscall happens only when data moves out of Python's buffer into the kernel.

## The three layers

<table><tr><th>Layer</th><th>Where</th><th>Survives kill -9?</th><th>Survives power cut?</th><th>How data gets to the next layer</th></tr>
<tr><td>1. Python buffer (BufferedWriter)</td><td>Inside my process's memory</td><td>No</td><td>No</td><td>write() syscall, triggered by flush(), close(), or a full buffer</td></tr>
<tr><td>2. Kernel page cache</td><td>Kernel memory</td><td>Yes</td><td>No</td><td>Kernel writes back on its own schedule, or on fsync()</td></tr>
<tr><td>3. Storage (APFS / SSD)</td><td>Disk</td><td>Yes</td><td>Yes, after fsync</td><td>n/a</td></tr></table>

Key point: `flush()` is a **Python method**, not a syscall. In the trace you only see the `write` that `flush()` triggers. Keep the Python layer and the kernel layer separate.

## Buffer size

First, let's find out how big the buffer can be.\
`python3 -c "import io; print(io.DEFAULT_BUFFER_SIZE)"`

This prints 8192, but that is only the fallback. When opening a file, Python calls `fstat` and uses the file's preferred block size (`st_blksize`) as the buffer size. The `fstat64 F=3` line right after `open` in every trace is that call. On this machine `st_blksize` is **4096**, so the real buffer is 4096 bytes.

This also explains the early v1 result where 100 records of 64 bytes gave 2 writes: 100 × 64 = 6400 bytes overflows a 4096-byte buffer once (one write when full, one for the rest). With an 8192-byte buffer it would have been 1 write.

## Noise lines in every trace

<table><tr><th>Trace line</th><th>Meaning</th></tr>
<tr><td>open F=3 (_WC_T______X___)</td><td>Opens the file. Flags: <b>W</b>rite, <b>C</b>reate, <b>T</b>runcate. The file exists at 0 bytes from this moment.</td></tr>
<tr><td>fstat64 F=3</td><td>The file object stats the file (checks it isn't a directory, learns <code>st_blksize</code>). The buffered layer later uses <code>st_blksize</code> as its buffer size.</td></tr>
<tr><td>2 × ioctl F=3</td><td>Python checking whether the file is a terminal (isatty).</td></tr>
<tr><td>lseek F=3 &lt;SEEK_CUR&gt;</td><td>Python asking for the starting position in the file.</td></tr>
<tr><td>ioctl and lseek missing (Variant 3)</td><td>They come from the buffered layer, which <code>buffering=0</code> skips. Only <code>open</code> and <code>fstat64</code> remain.</td></tr>
<tr><td>write F=1 B=0xf</td><td>My print marker going to stdout (F=1).</td></tr>
<tr><td>RdMeta[S] lines before open</td><td>Metadata reads on disk while resolving the path. Not part of the experiment.</td></tr></table>

## Script

`trace_writes.py <variant>` where variant is `buffered`, `flush`, `unbuffered`, or `big`.

<table><tr><th>Part</th><th>What it does</th></tr>
<tr><td>Records</td><td>10 records of 20 bytes each, time.sleep(2) after each record</td></tr>
<tr><td>Flush phase</td><td>Prints "about to flush", calls flush(), then sleeps about 15 s (window for kill -9)</td></tr>
<tr><td>Close phase</td><td>Prints "about to close", then close()</td></tr>
<tr><td>Prints</td><td>flush=True so the markers line up with the trace timestamps</td></tr></table>

The experiments below are about predicting the `write` calls for writing 10 records of 20 bytes each (200 bytes in total), except Variant 4, which writes 10 records of 10,000 bytes (100,000 bytes in total).

<table><tr><th>Variant</th><th>Each record does</th><th>write calls?</th><th>fsync calls?</th></tr>
<tr><td>1 buffered</td><td>f.write()</td><td></td><td>0</td></tr>
<tr><td>2 flush</td><td>f.write() + f.flush()</td><td></td><td>0</td></tr>
<tr><td>3 unbuffered</td><td>f.write() with buffering=0</td><td></td><td>0</td></tr>
<tr><td>4 big</td><td>f.write() of a 10,000-byte record, 10 times</td><td></td><td>0</td></tr></table>

---

## Variant 1: buffered writes, no flush after each record

**Each record does:** `f.write()` only.

**Prediction (written before the run):**

- Number of `write` syscalls to F=3:
- Size (`B=`):
- Moment it happens (during loop / at `flush()` / at `close()`):

**Result (traced):**

```
$ sudo fs_usage -w -f filesys 42333
13:56:33.924962  RdMeta[S]  D=0x0008ff28  B=0x1000  /dev/disk3  /dev/disk3  0.000872 W Python.269095
13:56:33.925118  RdMeta[S]  D=0x00036aba  B=0x1000  /dev/disk3  /dev/disk3  0.000141 W Python.269095
13:56:33.925288  RdMeta[S]  D=0x0009450b  B=0x1000  /dev/disk3  /dev/disk3  0.000096 W Python.269095
13:56:33.925401  RdMeta[S]  D=0x0009d3d6  B=0x1000  /dev/disk3  /dev/disk3  0.000105 W Python.269095
13:56:33.925456  open       F=3  (_WC_T______X___)  test_data.bin           0.001615   Python.269095
13:56:33.925469  fstat64    F=3                                             0.000011   Python.269095
13:56:33.925500  ioctl      F=3  [ 25] <CMD=0x4004667a>                     0.000004   Python.269095
13:56:33.925502  ioctl      F=3  [ 25] <CMD=0x40487413>                     0.000001   Python.269095
13:56:33.925563  lseek      F=3  O=0x00000000  <SEEK_CUR>                   0.000003   Python.269095
13:56:53.971006  write      F=1  B=0xf                                      0.000051   Python.269095
13:56:53.971162  write      F=3  B=0xc8                                     0.000144   Python.269095
13:57:08.974378  write      F=1  B=0xf                                      0.000032   Python.269095
13:57:08.974429  close      F=3                                             0.000024   Python.269095
13:57:08.981935  exit                                                       0.000064   Python.269095
```

**Reading it:**

<table><tr><th>Observation</th><th>What it means</th></tr>
<tr><td>Exactly 1 write to F=3, B=0xc8 = 200 bytes = 10 × 20</td><td>All records left the buffer in a single write.</td></tr>
<tr><td>It appears right after the "about to flush" marker</td><td>flush() caused it, not the loop.</td></tr>
<tr><td>open at :33.925, write at :53.971 (20.05 s apart)</td><td>That is 10 × 2 s of sleeping. Nothing reached the kernel during the loop; all 200 bytes sat in the Python buffer.</td></tr>
<tr><td>No second write to F=3 at close</td><td>The buffer was already empty, so close() had nothing to push.</td></tr></table>

**Where my prediction was right or wrong, and why:**

---

## Variant 2: flush after every record

**Each record does:** `f.write()` + `f.flush()`.

**Prediction (written before the run):**

- Number of `write` syscalls to F=3:
- Size (`B=`) of each:
- Spread out or all at once? Spacing:
- Does the extra `flush()` after the loop produce an 11th write? Why / why not:

**Result (traced):**

```
$ sudo fs_usage -w -f filesys 55917
15:47:51.483342  RdMeta[S]  D=0x0000d8be  B=0x1000  /dev/disk3  /dev/disk3  0.000237 W Python.376497
15:47:51.483506  RdMeta[S]  D=0x000947ac  B=0x1000  /dev/disk3  /dev/disk3  0.000104 W Python.376497
15:47:51.483590  RdMeta[S]  D=0x0000aab8  B=0x1000  /dev/disk3  /dev/disk3  0.000074 W Python.376497
15:47:51.483742  RdMeta[S]  D=0x000926b6  B=0x1000  /dev/disk3  /dev/disk3  0.000103 W Python.376497
15:47:51.483801  open       F=3  (_WC_T______X___)  test_data.bin           0.000882   Python.376497
15:47:51.483835  fstat64    F=3                                             0.000014   Python.376497
15:47:51.483870  ioctl      F=3  [ 25] <CMD=0x4004667a>                     0.000004   Python.376497
15:47:51.483872  ioctl      F=3  [ 25] <CMD=0x40487413>                     0.000001   Python.376497
15:47:51.483945  lseek      F=3  O=0x00000000  <SEEK_CUR>                   0.000014   Python.376497
15:47:51.484165  write      F=3  B=0x14                                     0.000056   Python.376497
15:47:53.489495  write      F=3  B=0x14                                     0.000115   Python.376497
15:47:55.494713  write      F=3  B=0x14                                     0.000082   Python.376497
15:47:57.497963  write      F=3  B=0x14                                     0.000127   Python.376497
15:47:59.503036  write      F=3  B=0x14                                     0.000047   Python.376497
15:48:01.508244  write      F=3  B=0x14                                     0.000106   Python.376497
15:48:03.508592  write      F=3  B=0x14                                     0.000131   Python.376497
15:48:05.513855  write      F=3  B=0x14                                     0.000143   Python.376497
15:48:07.517719  write      F=3  B=0x14                                     0.000131   Python.376497
15:48:09.518449  write      F=3  B=0x14                                     0.000139   Python.376497
15:48:11.523946  write      F=1  B=0xf                                      0.000061   Python.376497
15:48:26.529129  write      F=1  B=0xf                                      0.000049   Python.376497
15:48:26.529247  close      F=3                                             0.000058   Python.376497
15:48:26.536192  exit                                                       0.000077   Python.376497
```

**Earlier evidence (v1, 100 records):** 100 × `write F=3 B=0x14` (0x14 = 20 bytes each).

**Reading it:**

<table><tr><th>Observation</th><th>What it means</th></tr>
<tr><td>10 writes to F=3, each B=0x14 (20 bytes), about 2 s apart</td><td>One write per record, each lined up with that record's pause. flush() is not visible itself; only the write it triggers is.</td></tr>
<tr><td>After the last record, the only F=3 event is close</td><td>The extra flush() after the loop produced no 11th write. The buffer was empty, so there was nothing to send and no syscall was made.</td></tr></table>

**Where my prediction was right or wrong, and why:**

---

## Variant 3: unbuffered (`buffering=0`)

**Each record does:** `f.write()` on a raw file object (no BufferedWriter).

**Try first:** open in text mode with `buffering=0` once and read the error. Record it here:

```
$ python3 -c 'open("t.txt","w",buffering=0)'
Traceback (most recent call last):
  File "<string>", line 1, in <module>
ValueError: can't have unbuffered text I/O
```

`buffering=0` is only allowed in binary mode, so the script uses `"wb"`.

**Prediction (written before the run):**

- Number of `write` syscalls to F=3:
- Size (`B=`) of each:
- Moment each happens:
- What does each `f.write()` turn into when there is no buffer?

**Result (traced):**

```
$ sudo fs_usage -w -f filesys 62162
16:06:21.170111  RdMeta[S]  D=0x0008d043  B=0x1000  /dev/disk3  /dev/disk3  0.000807 W Python.409967
16:06:21.170259  RdMeta[S]  D=0x000385e5  B=0x1000  /dev/disk3  /dev/disk3  0.000123 W Python.409967
16:06:21.170441  RdMeta[S]  D=0x00094c04  B=0x1000  /dev/disk3  /dev/disk3  0.000134 W Python.409967
16:06:21.170583  RdMeta[S]  D=0x0000aab8  B=0x1000  /dev/disk3  /dev/disk3  0.000122 W Python.409967
16:06:21.170753  RdMeta[S]  D=0x0008eabb  B=0x1000  /dev/disk3  /dev/disk3  0.000119 W Python.409967
16:06:21.170818  open       F=3  (_WC_T______X___)  test_data.bin           0.001653   Python.409967
16:06:21.170831  fstat64    F=3                                             0.000007   Python.409967
16:06:21.171098  write      F=3  B=0x14                                     0.000035   Python.409967
16:06:23.176545  write      F=3  B=0x14                                     0.000122   Python.409967
16:06:25.181865  write      F=3  B=0x14                                     0.000117   Python.409967
16:06:27.187097  write      F=3  B=0x14                                     0.000140   Python.409967
16:06:29.192342  write      F=3  B=0x14                                     0.000143   Python.409967
16:06:31.193755  write      F=3  B=0x14                                     0.000115   Python.409967
16:06:33.198526  write      F=3  B=0x14                                     0.000120   Python.409967
16:06:35.199128  write      F=3  B=0x14                                     0.000125   Python.409967
16:06:37.204317  write      F=3  B=0x14                                     0.000111   Python.409967
16:06:39.207902  write      F=3  B=0x14                                     0.000133   Python.409967
16:06:41.213118  write      F=1  B=0xf                                      0.000035   Python.409967
16:06:56.217729  write      F=1  B=0xf                                      0.000054   Python.409967
16:06:56.217824  close      F=3                                             0.000054   Python.409967
16:06:56.224409  exit                                                       0.000072   Python.409967
```

**Reading it:**

<table><tr><th>Observation</th><th>What it means</th></tr>
<tr><td>10 writes to F=3, each B=0x14 (20 bytes), about 2 s apart</td><td>Same pattern as Variant 2, but without calling flush(). With no buffer, each f.write() goes straight to the kernel as one write syscall.</td></tr>
<tr><td>No ioctl and no lseek lines after fstat64</td><td>Those come from the buffered layer, which buffering=0 skips.</td></tr></table>

**Where my prediction was right or wrong, and why:**

---

## Variant 4: one record larger than the buffer

**Each record does:** `f.write()` of a 10,000-byte record (bigger than both 4096 and 8192), 10 times: 10 records of 10,000 bytes each, one f.write() per record.

**Prediction (written before the run):**

- Does Python copy it into the buffer in pieces, or hand it to the kernel directly?
- Number of `write` syscalls to F=3:
- `B=` value(s):

**Result (traced):**

```
$ sudo fs_usage -w -f filesys 69295
16:47:01.205440  RdMeta[S]  D=0x0008eb06  B=0x1000  /dev/disk3  /dev/disk3  0.000846 W Python.447383
16:47:01.205644  RdMeta[S]  D=0x000133c7  B=0x1000  /dev/disk3  /dev/disk3  0.000128 W Python.447383
16:47:01.205831  RdMeta[S]  D=0x0000aab8  B=0x1000  /dev/disk3  /dev/disk3  0.000135 W Python.447383
16:47:01.205911  open       F=3  (_WC_T______X___)  test_data.bin           0.001437   Python.447383
16:47:01.205920  fstat64    F=3                                             0.000005   Python.447383
16:47:01.205947  ioctl      F=3  [ 25] <CMD=0x4004667a>                     0.000003   Python.447383
16:47:01.205949  ioctl      F=3  [ 25] <CMD=0x40487413>                     0.000001   Python.447383
16:47:01.205982  lseek      F=3  O=0x00000000  <SEEK_CUR>                   0.000002   Python.447383
16:47:01.206138  write      F=3  B=0x2710                                   0.000041   Python.447383
16:47:03.211602  write      F=3  B=0x2710                                   0.000166   Python.447383
16:47:05.216762  write      F=3  B=0x2710                                   0.000048   Python.447383
16:47:07.218036  write      F=3  B=0x2710                                   0.000079   Python.447383
16:47:09.223330  write      F=3  B=0x2710                                   0.000161   Python.447383
16:47:11.225035  write      F=3  B=0x2710                                   0.000061   Python.447383
16:47:13.230328  write      F=3  B=0x2710                                   0.000168   Python.447383
16:47:15.234820  write      F=3  B=0x2710                                   0.000146   Python.447383
16:47:17.240024  write      F=3  B=0x2710                                   0.000092   Python.447383
16:47:19.242539  write      F=3  B=0x2710                                   0.000116   Python.447383
16:47:21.247591  write      F=1  B=0xf                                      0.000060   Python.447383
16:47:36.251937  write      F=1  B=0xf                                      0.000065   Python.447383
16:47:36.252057  close      F=3                                             0.000057   Python.447383
16:47:36.260545  exit                                                       0.000081   Python.447383
```

**Reading it:**

<table><tr><th>Observation</th><th>What it means</th></tr>
<tr><td>10 writes to F=3, each B=0x2710 (10,000 bytes), about 2 s apart</td><td>Each oversized record went to the kernel as one write of its full size, not in 4096-byte pieces.</td></tr>
<tr><td>The writes are spread out, not at flush()</td><td>A record bigger than the buffer does not wait in it; it is written as soon as f.write() is called.</td></tr></table>

**Where my prediction was right or wrong, and why:**

---

## Variant 5: the kill test (SIGKILL, twice)

`kill -9` ends the process immediately. Nothing in my code runs: no `flush`, no `close`. Only layer 1 (the Python buffer) dies with the process. Layers 2 and 3 are untouched.

<table><tr><th></th><th>Kill 1</th><th>Kill 2</th></tr>
<tr><td>When</td><td>During the loop, before flush()</td><td>After flush(), before close() (during the long sleep)</td></tr>
<tr><td>Command</td><td>kill -9 &lt;PID&gt;</td><td>kill -9 &lt;PID&gt;</td></tr>
<tr><td>Does the file exist?</td><td>Yes (open created and truncated it)</td><td>Yes</td></tr>
<tr><td>Size (wc -c)</td><td>0</td><td>200</td></tr>
<tr><td>Contents (xxd)</td><td>empty</td><td>REC-00 to REC-09 (all 10 records)</td></tr></table>

### Kill 1: during a pause before `flush()`

Run `buffered`, and from another terminal during the loop: `kill -9 <PID>`. Then:

```
wc -c test_data.bin
xxd test_data.bin
```

**Prediction (written before the kill):**

- Does the file exist at all? Why? (Hint: what did `open` do?)
- Size:
- Contents:

**Result:**

```
$ sudo fs_usage -w -f filesys 72237
16:55:27.418448  RdMeta[S]  D=0x0000c108  B=0x1000  /dev/disk3  /dev/disk3  0.000795 W Python.462094
16:55:27.418649  RdMeta[S]  D=0x00094d93  B=0x1000  /dev/disk3  /dev/disk3  0.000119 W Python.462094
16:55:27.418783  RdMeta[S]  D=0x0000aab8  B=0x1000  /dev/disk3  /dev/disk3  0.000118 W Python.462094
16:55:27.418945  RdMeta[S]  D=0x0008c84e  B=0x1000  /dev/disk3  /dev/disk3  0.000103 W Python.462094
16:55:27.419119  RdMeta[S]  D=0x0008e28a  B=0x1000  /dev/disk3  /dev/disk3  0.000105 W Python.462094
16:55:27.419180  open       F=3  (_WC_T______X___)  test_data.bin           0.001775   Python.462094
16:55:27.419218  fstat64    F=3                                             0.000022   Python.462094
16:55:27.419258  ioctl      F=3  [ 25] <CMD=0x4004667a>                     0.000005   Python.462094
16:55:27.419260  ioctl      F=3  [ 25] <CMD=0x40487413>                     0.000001   Python.462094
16:55:27.419341  lseek      F=3  O=0x00000000  <SEEK_CUR>                   0.000003   Python.462094
16:55:29.406581  exit                                                       0.000060   Python.462094

$ wc -c test_data.bin
       0 test_data.bin
$ xxd test_data.bin
(no output: the file is empty)
```

**Reading it:**

<table><tr><th>Observation</th><th>What it means</th></tr>
<tr><td>File exists with 0 bytes</td><td>open used Create + Truncate, so the file was created empty at that moment.</td></tr>
<tr><td>No write to F=3 before exit</td><td>Nothing had left the Python buffer, so the kernel never received any record.</td></tr>
<tr><td>exit at :29.406, about 1.99 s after lseek</td><td>That is when my kill -9 landed, during the first pause. Only the first 20-byte record was in the buffer, and it died with the process.</td></tr></table>

### Kill 2: after `flush()`, before `close()`

Run `buffered`, wait for `about to flush`, then `kill -9 <PID>` during the long sleep.

**Prediction (written before the kill):**

- Size:
- Contents (how many records survive?):

**Result:**

```
$ sudo fs_usage -w -f filesys 8549
17:31:23.833627  RdMeta[S]  D=0x0008d9bd  B=0x1000  /dev/disk3  /dev/disk3  0.000740 W Python.524767
17:31:23.833754  RdMeta[S]  D=0x0000f39c  B=0x1000  /dev/disk3  /dev/disk3  0.000107 W Python.524767
17:31:23.833943  RdMeta[S]  D=0x00099bae  B=0x1000  /dev/disk3  /dev/disk3  0.000133 W Python.524767
17:31:23.834055  RdMeta[S]  D=0x0000aab8  B=0x1000  /dev/disk3  /dev/disk3  0.000103 W Python.524767
17:31:23.834204  RdMeta[S]  D=0x0008c96c  B=0x1000  /dev/disk3  /dev/disk3  0.000097 W Python.524767
17:31:23.834249  open       F=3  (_WC_T______X___)  test_data.bin           0.001521   Python.524767
17:31:23.834274  fstat64    F=3                                             0.000016   Python.524767
17:31:23.834300  ioctl      F=3  [ 25] <CMD=0x4004667a>                     0.000004   Python.524767
17:31:23.834303  ioctl      F=3  [ 25] <CMD=0x40487413>                     0.000001   Python.524767
17:31:23.834375  lseek      F=3  O=0x00000000  <SEEK_CUR>                   0.000004   Python.524767
17:31:43.879501  write      F=1  B=0xf                                      0.000053   Python.524767
17:31:43.879633  write      F=3  B=0xc8                                     0.000120   Python.524767
17:31:44.838883  WrData[A]  D=0x035a8646  B=0x1000  /dev/disk3s5  test_data.bin  0.000036 W Python.524767
17:31:44.838890  exit                                                       0.000108   Python.524767

$ wc -c test_data.bin
     200 test_data.bin
$ xxd test_data.bin
00000000: 5245 432d 3030 3a2e 2e2e 2e2e 2e2e 2e2e  REC-00:.........
00000010: 2e2e 2e0a 5245 432d 3031 3a2e 2e2e 2e2e  ....REC-01:.....
00000020: 2e2e 2e2e 2e2e 2e0a 5245 432d 3032 3a2e  ........REC-02:.
00000030: 2e2e 2e2e 2e2e 2e2e 2e2e 2e0a 5245 432d  ............REC-
00000040: 3033 3a2e 2e2e 2e2e 2e2e 2e2e 2e2e 2e0a  03:.............
00000050: 5245 432d 3034 3a2e 2e2e 2e2e 2e2e 2e2e  REC-04:.........
00000060: 2e2e 2e0a 5245 432d 3035 3a2e 2e2e 2e2e  ....REC-05:.....
00000070: 2e2e 2e2e 2e2e 2e0a 5245 432d 3036 3a2e  ........REC-06:.
00000080: 2e2e 2e2e 2e2e 2e2e 2e2e 2e0a 5245 432d  ............REC-
00000090: 3037 3a2e 2e2e 2e2e 2e2e 2e2e 2e2e 2e0a  07:.............
000000a0: 5245 432d 3038 3a2e 2e2e 2e2e 2e2e 2e2e  REC-08:.........
000000b0: 2e2e 2e0a 5245 432d 3039 3a2e 2e2e 2e2e  ....REC-09:.....
000000c0: 2e2e 2e2e 2e2e 2e0a                      ........
```

**Reading it:**

<table><tr><th>Evidence</th><th>What it means</th></tr>
<tr><td>write F=3 B=0xc8 (200 bytes) right after the "about to flush" marker</td><td>flush() moved all 10 records from the Python buffer into the kernel (layer 1 to layer 2).</td></tr>
<tr><td>wc -c says 200, and xxd shows REC-00 through REC-09</td><td>All 10 records are in the file. Each is 20 bytes: <code>REC-00:</code> + dots + a newline. 10 × 20 = 200 = 0xc8.</td></tr>
<tr><td>No close line before exit</td><td>My code never reached close(). The data survived anyway, because the write had already put it in the kernel.</td></tr>
<tr><td>exit at :44.838890, about 0.96 s after the 200-byte write</td><td>That is when my kill -9 landed, during the 15 s sleep.</td></tr>
<tr><td>WrData[A] B=0x1000 test_data.bin at :44.838883, 7 µs before exit</td><td>The kernel wrote the dirty page to disk (asynchronous, [A]). I can't tell from the trace what triggered it, only that it happened right at exit.</td></tr></table>

**Trace note:** in both kills there is no `close`, and none of my code's markers appear after the kill. The `exit` line is the kernel tearing the process down, not Python shutting down cleanly.

**Where my predictions were right or wrong, and why:**

**Link to the three-layer table:** (draft, revise in your own words)

Both kills used the same program and the same `kill -9`; the only difference was whether `flush()` had run. In Kill 1 the 20 bytes were still in layer 1, the Python buffer inside my process's memory, so they vanished when the process died, and the file stayed at the 0 bytes that `open` had left. In Kill 2 `flush()` had already pushed all 200 bytes into layer 2, the kernel page cache, which belongs to the kernel and not to my process, so all 10 records survived with no `close`. This shows data surviving **process death**. It does not show surviving a **power cut**: the page cache is still memory, and only `fsync` forces layer 2 down to layer 3. In Kill 2 the kernel happened to write the page to disk (`WrData[A]`) at the moment of `exit`, but nothing in my code guaranteed that.

---

## Bonus (archived, belongs to Phase 1): Experiment C, write + flush + fsync per record

Done in v1 with 100 records of 20 bytes each.

<table><tr><th>Experiment</th><th>Each record does</th><th>write calls?</th><th>fsync calls?</th></tr>
<tr><td>A</td><td>f.write()</td><td>1</td><td>0</td></tr>
<tr><td>B</td><td>f.write() + f.flush()</td><td>100</td><td>0</td></tr>
<tr><td>C</td><td>f.write() + f.flush() + os.fsync()</td><td>100</td><td>100</td></tr></table>

Note: A's `write` count is **1**, not 2. The earlier "2 writes" came from using 64-byte records (see Buffer size above).

### The three experiments side by side

<table><tr><th></th><th>A (no flush)</th><th>B (flush)</th><th>C (flush + fsync)</th></tr>
<tr><td>write syscalls</td><td>1</td><td>100</td><td>100</td></tr>
<tr><td>fsync syscalls</td><td>0</td><td>0</td><td>100</td></tr>
<tr><td>Disk writes (WrData)</td><td>1, when the kernel chose</td><td>1, when the kernel chose</td><td>100, one per record</td></tr>
<tr><td>Time for the loop (approx.)</td><td>0.07 ms</td><td>0.6 ms</td><td>4.5 ms</td></tr>
<tr><td>Survives a power cut?</td><td>No</td><td>No</td><td>Yes, after each record</td></tr></table>

### What C shows that A and B didn't

1. In A and B, the disk write was `WrData[A]`: asynchronous, done whenever the kernel decided. In C it is `WrData[S]`: synchronous, so our program waited until the disk confirmed. That wait is what being safe on disk costs.

2. **The same block was written 100 times.** Every disk write has the same `D=0x00ced33c`. The disk writes whole 4 KB blocks (`B=0x1000`), so to save each 20-byte record it rewrote the entire block:

   - You saved 100 × 20 = 2,000 bytes of data.
   - The disk wrote 100 × 4,096 = 409,600 bytes.
   - That's about 200 times more written than needed, which is called **write amplification**.

3. **Safety comes at a cost.** C was about 7 times slower than B and about 60 times slower than A. On a Mac, plain fsync also doesn't force the drive to empty its own cache. `F_FULLFSYNC` does, and it's even slower. That can be a follow-up experiment.

### Why this matters for Atlas

A database has to choose between:

- Being fast (A and B): if the power goes out, the last records are lost.
- Being safe (C): every record costs a full disk round trip.

> Real databases use a middle ground called **group commit**. They collect many records and call fsync once for all of them. The data is safe only up to the last fsync; records written since then can still be lost. The trade-off is that each record is acknowledged later, in exchange for far fewer fsync calls. The WAL in Atlas will be built on this idea.

---

## Reading

- [ ] OSTEP chapter 4 (processes)
- [ ] OSTEP chapter 6 (limited direct execution)
- [ ] OSTEP chapter 39, through the `fsync` section

## Finish

- [ ] Script, notes and traces committed
- [ ] Checkpoint answers and lab report sent to mentor