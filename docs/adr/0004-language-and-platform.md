# ADR 0004: Language, platform and filesystem scope

- **Status:** Accepted
- **Date:** 2026-12-10
- **Deciders:** Project owner
- **Closes:** D1

## Context

Durability depends on what the operating system and filesystem actually guarantee:
whether `fsync` reaches stable storage, whether `rename` is atomic, whether a directory
must be synced. A claim such as "acknowledged writes survive power loss" is only
meaningful for the platforms it was reasoned about and tested on. This ADR fixes those
platforms.

## Decision

### Language

- **CPython 3.11 or newer** (`requires-python = ">=3.11"`). 3.11 is the oldest version
  with `typing.Self`, which the code uses.
- **No runtime dependencies.** The package uses only the standard library. `pytest` and
  `hypothesis` are development dependencies.

### Operating systems

<table>
  <thead>
    <tr>
      <th>Platform</th>
      <th>Role</th>
      <th>Sync primitive</th>
      <th>Tested in CI</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>macOS</td>
      <td>Development platform</td>
      <td><code>fcntl(F_FULLFSYNC)</code>, falling back to <code>fsync</code></td>
      <td>Yes (Python 3.12)</td>
    </tr>
    <tr>
      <td>Linux</td>
      <td>Supported</td>
      <td><code>fsync</code></td>
      <td>Yes (Python 3.11 and 3.12)</td>
    </tr>
    <tr>
      <td>Windows</td>
      <td>Not supported</td>
      <td>n/a</td>
      <td>No</td>
    </tr>
  </tbody>
</table>

Windows is excluded because the code relies on POSIX behaviour: `fcntl`, `O_APPEND`
semantics, syncing a directory through a file descriptor, and `rename` replacing an open
file.

### Filesystems

Durability reasoning assumes a local, journaling POSIX filesystem: **APFS** on macOS and
**ext4** on Linux (the filesystems of the CI runners). Network filesystems (NFS, SMB),
FUSE filesystems and cloud-synced folders are not supported, because their `fsync` and
`rename` guarantees vary.

### On-disk byte order

All on-disk integers are little-endian, whatever the host's byte order (ADR 0002). A
database directory can be moved between supported platforms.

### Process model

One process opens a database directory at a time (ADR 0001 non-goal). Python threads
are covered separately by D14 (Phase 8).

## Consequences

- CI runs on both macOS and Linux, so both sync paths (`F_FULLFSYNC` and `fsync`) are
  exercised on every PR.
- Using only the standard library keeps installation simple and keeps every piece of
  I/O behaviour visible in this codebase.
- **Not enforced yet:** nothing stops a second process from opening the same directory.
  An advisory lock (`fcntl.flock` on a `LOCK` file) is the planned mechanism and needs
  its own decision when the engine gets an `open()`.
- **Unverified assumption:** that APFS and ext4 provide the `rename` and directory-sync
  behaviour the manifest design (D9) will rely on. D9's ADR must cite sources for it.

## Alternatives considered

- **Support Windows.** Rejected for now: different file-locking, rename and sync
  semantics would double the durability reasoning for a platform not used in
  development.
- **Python 3.12 only.** Rejected: nothing needs 3.12 features, and testing on 3.11 too
  costs little.
- **Use a third-party library for file I/O or checksums.** Rejected: the point of the
  project is to control and understand every byte that reaches disk.
