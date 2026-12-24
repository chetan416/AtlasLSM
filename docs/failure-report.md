# Failure report

The bugs the test suite caught during development. Each now has a test that would fail if
it came back.

## 1. A new WAL file could vanish on power loss, taking synced records with it

- **Symptom:** after a simulated power cut, the WAL file was missing entirely, although
  every record in it had been synced.
- **Detected by:** `SimStorage`, the first time it existed. It makes a new file's
  directory entry durable only after the directory itself is synced.
- **Root cause:** `WalWriter` synced the file's data but never its directory entry.
  POSIX treats creating a file as a change to the directory.
- **Fix:** the writer syncs the directory once, when it creates the file.
- **Guard:** `test_creating_a_log_syncs_the_directory_once`, plus every power-loss test.
  Removing the sync fails 214 tests.

## 2. A crash could keep the new MANIFEST but lose a segment it lists

- **Symptom:** none under the first crash model, which kept unsynced directory changes
  only as a prefix, in the order they were made.
- **Detected by:** a mutation check that removed the directory sync after the manifest
  rename and still passed. That showed the crash model was weaker than ADR 0005 A2
  ("Atlas must not depend on the order of unsynced writes"). With the model fixed to
  keep any subset of unsynced directory changes, the bug appeared.
- **Root cause:** a new segment's creation and the manifest rename were made durable by
  the same directory sync. A crash between them could keep the rename but drop the
  segment's directory entry.
- **Fix:** `manifest.publish` syncs the directory before the rename as well as after it.
- **Guard:** removing either sync now fails the crash-at-every-call test.

## 3. Damage to the WAL header's reserved bytes went unnoticed

- **Detected by:** the every-single-bit-flip test, as soon as the header was added.
- **Root cause:** the reader checked the magic and the version but not the two reserved
  bytes, so a flipped bit there returned the log as valid.
- **Fix:** the reserved bytes must be zero, otherwise the file is reported as corrupt.
- **Guard:** `test_every_single_bit_flip_yields_only_a_clean_prefix`.

## 4. Released snapshots kept old versions alive in the last level for ever

- **Symptom:** after releasing a snapshot and calling `compact_all()`, both versions of
  every key were still on disk.
- **Detected by:** `test_released_snapshot_lets_compaction_collect_old_versions`.
- **Root cause:** `compact_all()` merged each level into the next, but the last level
  was never rewritten. Versions kept there for a snapshot stayed after it was released.
- **Fix:** `compact_all()` ends by compacting the last level onto itself.
- **Guard:** the test above and `test_snapshot_holds_a_deleted_value_until_released`.

## 5. Mistakes in the tests themselves

Not engine bugs, but worth recording, because a wrong test is worse than no test:

- **A fault that outlived its test step.** The recovery-idempotency test armed a fault for
  the N-th storage call. When recovery finished in fewer calls, the fault fired later in
  an unrelated check. Fix: `SimStorage.clear_faults()`.
- **A benchmark that measured nothing.** The first benchmark probed absent keys larger
  than any stored key, so every file was skipped by its key range and the Bloom filter
  was never exercised. Absent keys now fall between stored keys.
- **A mutation that silently did not apply.** A `sed` pattern with the wrong indentation
  left the code unchanged, so "all tests pass" meant nothing. Mutation scripts now
  assert that their pattern matched exactly once.
