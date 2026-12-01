
# Lab 0: What really happens when Python writes a file

## Goal: What actually happens between any program's write() and the data being safe on disk, and what does each layer cost ?

## Setup: currently working on macOS version: Golden Gate 27.2, Chip: M4, File System: APFS Group, Python version: 3.12.1

## Method: When any 'Program' started execution, initially the 'process' will be created in OS for the Instrcutions there in program, for every process created for program it will generates unique 'PID'. we are about know that PID of this Program first and then we will pause it for a while by passing Enter we will continue the execution in between we will trace the process with its generated PID

A syscall happens ony when data moves from python buffer into the kernel.

First, let's find out how big the buffer can be.
python3 -c "import io; print(io.DEFAULT_BUFFER_SIZE)"

Python's buffer default size, The actual buffer can differ depending on the file system, which our trace will help reveal.

The below experiment we perform all about the predicting the write calls for the writing 100 records of 20 bytes for each one.

Experiment	Each record does	                write calls?	fsync calls?
A	        f.write()	                            1               0
B	        f.write() + f.flush()	                100	            0
C	        f.write() + f.flush() + os.fsync()	    100	            100

For Experiment A i predicted write call will be 1 because python's buffer size is 8192 and the required bytes for each record is 20 bytes so total 100 records needed 2000 bytes in 8192 so one write call is enough. In trace.txt Experiment A consists two write calls because i used 64 instead 20 bytes.

For Experiment B i predicted write calls will be 100 because for every record it was going to flush, and each one is 20 bytes.

For Experiment C i predicted 100 write calls and 100 flush calls and 100 disk writes.

## The Three experiments side by side

	                A (no flush)	            B (flush)	                    C (flush + fsync)
write syscalls	        2	                        100	                                100
fsync syscalls	        0	                        0	                                100
Disk writes (WrData)	1, when the kernel chose	1, when the kernel chose	100, one per record
Time for the loop (approx.)	0.07 ms	                0.6 ms	                            4.5 ms
Survives a power cut?	No	                        No	                        Yes, after each record

## What C shows that A and B didn't

1. In A and B, disk write was WrData[A]: asynchronous, done whenever the kernel decided. In C it's WrData[S]: synchronous, so our program waited until disk confirmed. Each record follows the same pattern: write, then the disk write, then fsync returns. That's what being safe on disk costs.

2. The same block was written 100 times. Every disk write has the same D=0x00ced33c, which is the location on disk. The disk writes in whole 4 KB blocks (B=0x1000) and can't write just 20 bytes. So to save each 20-byte record, it rewrote the entire block:

You saved 100 × 20 = 2,000 bytes of data.
The disk wrote 100 × 4,096 = 409,600 bytes.
That's about 200 times more written than needed, which is called write amplification.

3. Safety comes at a cost. C was about 7 times slower than B and about 60 times slower than A. On a Mac, plain fsync also doesn't force the drive to empty its own cache. F_FULLFSYNC does, and it's even slower. You can try that as a bonus experiment later.

Why this matters for Atlas
A database has to choose between:

Being fast (A and B): if the power goes out, the last records are lost.
Being safe (C): every record costs a full disk round trip.
Real databases use a middle ground called group commit. They collect many records and call fsync once for all of them. If C had used 1 fsync per 100 records, it would have had A's speed and still been safe at the end. Your WAL in Atlas will be built on this idea.
