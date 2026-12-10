# Decision register

Every open design question from the implementation plan, the phase it must be closed
by, and the ADR that closes it. A decision that is still open blocks the phase that
needs it.

ADR numbers follow the order in which ADRs were written, not the D-numbers. ADRs are
never renumbered.

<table>
  <thead>
    <tr>
      <th>ID</th>
      <th>Decision</th>
      <th>Close by</th>
      <th>Status</th>
      <th>ADR</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>D1</td>
      <td>Language and platform scope: Python version, OS, filesystem</td>
      <td>Phase 0</td>
      <td>Closed</td>
      <td><a href="../adr/0004-language-and-platform.md">0004</a></td>
    </tr>
    <tr>
      <td>D2</td>
      <td>Failure model: process kill only, or power loss as well</td>
      <td>Phase 0</td>
      <td>Proposed, in review</td>
      <td><a href="../adr/0005-failure-model.md">0005</a></td>
    </tr>
    <tr>
      <td>D3</td>
      <td>Key and value domain: bytes vs. str, ordering, empty key, size limits</td>
      <td>Phase 1</td>
      <td>Closed</td>
      <td><a href="../adr/0001-api-contract-and-non-goals.md">0001</a></td>
    </tr>
    <tr>
      <td>D4</td>
      <td>Scan semantics: range bounds, iterator consistency</td>
      <td>Phase 1</td>
      <td>Closed</td>
      <td><a href="../adr/0001-api-contract-and-non-goals.md">0001</a></td>
    </tr>
    <tr>
      <td>D5</td>
      <td>Meaning of "acknowledged" and the sync policy options</td>
      <td>Phase 2</td>
      <td>Partly decided: sync on every write is the default, <code>sync_every_write=False</code> exists. Needs its own ADR, including how the weaker guarantee is shown in the API.</td>
      <td><a href="../adr/0002-wal-format-and-tail-policy.md">0002</a> (partial)</td>
    </tr>
    <tr>
      <td>D6</td>
      <td>WAL record format: fields, endianness, checksum coverage, version marker</td>
      <td>Phase 2</td>
      <td>Partly decided: no format version marker yet</td>
      <td><a href="../adr/0002-wal-format-and-tail-policy.md">0002</a> (partial)</td>
    </tr>
    <tr>
      <td>D7</td>
      <td>Recovery policy: torn tail vs. mid-log corruption</td>
      <td>Phase 3</td>
      <td>Partly decided: torn tail is truncated, corruption is reported. What the engine does on corruption is open.</td>
      <td><a href="../adr/0002-wal-format-and-tail-policy.md">0002</a> (partial)</td>
    </tr>
    <tr>
      <td>D8</td>
      <td>I/O error policy: poison, read-only, or retry</td>
      <td>Phase 3</td>
      <td>Partly decided: the WAL writer poisons itself. Engine-level policy is open.</td>
      <td><a href="../adr/0002-wal-format-and-tail-policy.md">0002</a> (partial)</td>
    </tr>
    <tr>
      <td>D9</td>
      <td>Live-set authority: manifest design and atomic publication method</td>
      <td>Phase 4</td>
      <td>Open</td>
      <td></td>
    </tr>
    <tr>
      <td>D10</td>
      <td>Segment format: data blocks, index, Bloom placement, footer, checksums</td>
      <td>Phase 4</td>
      <td>Open</td>
      <td></td>
    </tr>
    <tr>
      <td>D11</td>
      <td>Tombstone discard rule</td>
      <td>Phase 6</td>
      <td>Open</td>
      <td></td>
    </tr>
    <tr>
      <td>D12</td>
      <td>Compaction parameters: L0 trigger, level size ratio, stall behavior</td>
      <td>Phase 6</td>
      <td>Open</td>
      <td></td>
    </tr>
    <tr>
      <td>D13</td>
      <td>Snapshot lifetime and limits</td>
      <td>Phase 7</td>
      <td>Open</td>
      <td></td>
    </tr>
    <tr>
      <td>D14</td>
      <td>Concurrency contract: is the API thread-safe?</td>
      <td>Phase 8</td>
      <td>Open</td>
      <td></td>
    </tr>
  </tbody>
</table>

## Other ADRs

- [0003](../adr/0003-crash-testing-strategy.md): crash testing strategy. Not a numbered
  decision. It records how F1 in ADR 0005 is proven.
