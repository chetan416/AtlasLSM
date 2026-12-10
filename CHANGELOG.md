# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Each phase of the
implementation plan ends with a tag (v0.1 … v1.0).

## [Unreleased]

### Added
- `KVStore` contract, in-memory reference oracle and contract tests (ADR 0001).
- WAL record format with CRC-32 framing, `WalWriter` with fault poisoning, and
  `read_wal` / `truncate_wal` torn-tail handling (ADR 0002).
- `SIGKILL` crash harness with an ack protocol and a harness self-test (ADR 0003).
- GitHub Actions CI on every PR and a nightly 500-trial crash soak.
- LICENSE, CHANGELOG and `docs/vocabulary.md`.
- ADR 0004 (language and platform, D1), ADR 0005 (failure model, D2, proposed) and
  the decision register in `docs/decisions/`.

### Fixed
- `.gitignore` had two patterns merged on one line, so build output
  (`*.egg-info/`) was committed. It is now ignored and untracked.
