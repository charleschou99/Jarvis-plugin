# Has Jarvis seen this evidence before?

Jarvis records a look before a study or a search receives its observations. If the calculation fails, the look stays spent. The answer **fresh in this register** means the comparison found no prior use here. A folder or a writer that never shared its history remains outside that claim.

## Which results can I use?

| Finding | What it means | What to do |
|---|---|---|
| Fresh | The events are identifiable and the selected history has no sufficient match | Keep the history scope with the result. The study still needs its other checks. |
| Repeated | The same data, an identified event, a complete nonflat profit input or an identified nonzero trade was used earlier | Keep the attempt. Use a different holdout for independent evidence. |
| Unknown | An overlap may exist, a prior look cannot be resolved or the identifiers are insufficient | Inspect the source and the earlier study. A charge, label or booking date can change without creating new evidence. |
| Unregistered earlier study | The result predates this register or came from another writer | Preserve the original result. Add its earlier looks from the original records folder. |
| Register unavailable | The history cannot be read or updated | Reconnect the correct files. A new study must reserve its observations before receiving rows. |

Registration records **which data was used**. A separate receipt binds a new study's original facts. Rebuilding a missing index or importing an earlier look never manufactures that receipt for an old study. A registered look alone says nothing about whether the calculation or conclusion is right.

If a result predates registration, read it with `python -B run.py --state $folder show $run`. Keep the original study ID and the earlier scope of the finding. Reconcile the earlier folder using `add-looks` or join an enrolled pair as described below. Check the reported completion and read the same ID again. An incomplete reconciliation calls for the missing original inputs or records. If a decision requires an independent receipt, use a new study with genuinely independent data.

## Matching trades

- An existing source system may supply `source_ledger_id` and `source_entry_id` together. Use a durable identifier for the ledger and a unique identifier for the individual entry. An entry keeps that pair across corrected dates, amounts and export labels. Jarvis treats a repeated pair on a nonzero entry as the same evidence. Leave these optional fields out if the source cannot guarantee stable identities.
- For a new study, fill both fields or neither on each row. Each pair must be unique within that partition. Case, redundant whitespace and equivalent Unicode forms do not distinguish IDs. These checks leave old exports readable.
- Without this pair, the same distinctive trade ID, day and net amount count as a repeat. Include the strategy in the trade ID. A numeric sequence or a plain date can collide by chance, so it needs other evidence. Flat days contribute no trade match. Repeating an entire nonflat ledger or daily marks file still counts.
- Jarvis also checks the same gross component on the same named trade, three matching combinations of trade ID and day or of ID and amount, and varied sequences of eight daily amounts with matching first differences. These comparisons can catch changes to fees, units and settlement dates. They indicate **possible reuse**.
- With changed trade IDs, a whole excerpt can still match a longer book when every active amount is distinct, covers a separate date, and matches on that date only. This takes at least two dates. For partial matches, Jarvis asks for three distinct amounts on at least three dates and agreement on 10% of common active dates, up to 12 dates. It also compares a one-day displacement and the collision rate of the amounts in the submitted book. Where event and trading dates line up, calendar amounts outside both strategies' observed dates contribute no direct day match. Recurrent charges and cash interest alone provide weak evidence.
- These are screening rules. A few coincidences, transformed data or two similar strategies can still defeat an inference from P&L alone. Use the original source identity and preserve the underlying observation dates and outcome windows. Identical underlying observations stay used even when the economics differ.

## Existing shared register

One ordinary shared register still works. Its location comes from `JARVIS_EXPOSURE_FILE`. For an older records folder with a known history, use the matching version of the rows and the saved search logs.

The first shared write creates two small files beside the register. For `looks.db` they are `looks.db.checkpoint` and `looks.db.latest`. All three record the same commit. The journal also remembers its own reservations. A missing or stale file stops work. Neither side file contains enough information to rebuild the observations.

Close all clients before copying a register. Keep all three files. If you rename the register, rename its `.checkpoint` to match and keep the original `.latest` filename in the same directory. Point the setting at the primary file. Keep separately verified current backups. Restoring all three together can erase every sign of a later study from another folder.

Use current writers throughout the history. Before upgrading an older register, verify that you have the current copy. Protection starts with the first recorded commit. A separate old copy, a local-only folder or a writer that never shared this register can have unreported observations. Reconcile every original folder before claiming freshness.

```powershell
python -B run.py --state $folder add-looks
```

Repeat for each folder. The command adds digests of earlier looks and supplements their missing evidence. It preserves prior entries. A new study also reconciles its own folder. The first comparison of a large history can be slow. Jarvis prepares older profiles before taking the writer lock and checks their inputs again inside it.

`complete` describes the named folder. If `shared_history_complete` is false, the command returns a nonzero exit code. Even a readable copy of a study cannot account for the other writers on its missing shared register. A match still counts as reuse. Other holdouts stay uncertain. Reconnect the original register or follow the merge steps below.

Newly disclosed history can withdraw a saved validation. Jarvis rechecks the original holdout against that history on read, including when an older release already copied the same reservations and reconciliation adds zero rows. The stored study and interpretation remain available for audit. A later repeat in the same register leaves the earlier valid result intact.

A complete import of earlier reservations also records the register identity and reserved looks in the journal. This protects that folder against older study writers. Reconciliation needs write access to the folder. If the journal step is interrupted, the register keeps the reservations. Retry the same command with the same files. A folder with no reservations to import gains no protection from this command. For new or empty folders, use the independent enrollment procedure before sharing them with other clients.

An earlier search only contributes the recorded **training** partition. Its log, split and row digest must agree. If a study was interrupted before it saved the rows, its reserved partition may still account for the look. If records are missing, restore the correct copy before trying again. An unresolved older look can keep a profit study uncertain.

Ordinary exposure registers keep their decimal-aware reader requirement once they contain profit evidence. An older register holding only events can keep its older format when an explicit reconciliation has accounted for every look. Never reduce a file's version number manually.

## Optional independent checkpoint

Enrollment changes the selected files. Work offline on separate verified copies, keep the originals and close all clients. Use absolute paths on reliable storage with SQLite locking and rollback journals. The independent checkpoint holds a full copy of the register. Keep it outside every records folder and separate from ordinary register backups.

Use this option for local clients whose operator can keep **every participating folder connected**. Enrollment creates `jarvis-history-position.sqlite3` in each folder. A position is an opaque receipt for the latest change witnessed by that folder. The operator's checkpoint stores the member receipt locations. The shared register carries a digest of each location. Treat the checkpoint and the paths it contains as private. Moving a complete layout together works when the member folders were beneath the checkpoint directory.

By joining a folder you allow each participating Jarvis process to check two metadata tables in its journal. Each client needs file access to all enrolled journals. During research, Jarvis opens other journals read-only and uses SQLite to restrict those connections to the enrolled identities and reservation digests. It cannot read studies or data rows through those connections. Use this option only where the operator can grant that file access. Operating system permissions still govern what other software can read.

Offline `join` and `merge` need write access to an existing member journal when one is available. They store the membership list and new reservation digests there in the same transaction. This lets a surviving member detect a missing folder or import even if its separate position file was also restored.

In the example, `$active` is a new register or an intact ordinary register copy with its side files. `$witness` and `$latest` are unused file paths outside the records folders. `$other` is an optional earlier register copy. `$a` and `$b` are records copies or empty directories. Run the commands from the checkout.

Keep `$latest` outside the set of files you might restore together. It records the last commit and its path is fixed at enrollment. The checkpoint retains that path. Omitting `--latest` creates `<witness>.latest` next to the checkpoint. The portable agent requires a marker within its selected portable layout. Preserve the small `<active>.latest` enrollment record and any retired side files to prevent accidental reuse of a former writer.

```powershell
python -B -m kit.history create --register $active --authority $witness --latest $latest
python -B -m kit.history merge --register $active --authority $witness --earlier $other
python -B -m kit.history join --register $active --authority $witness --state $a
python -B -m kit.history join --register $active --authority $witness --state $b
python -B -m kit.history status --register $active --authority $witness
python -B -m kit.history audit --register $active --authority $witness --state $a --state $b
```

Skip `merge` when there is only one register. Merge each ordinary register **before** joining its records. When recovering a partial shared import, use the provisional register as `$active` and merge the original shared register as `$other`. If the two releases used different observation digests, append `--state $a` to `merge` for the original study folder. Repeat `--state` for other folders as needed. Jarvis must reproduce both partitions from the same saved inputs and match the original reservation. Conflicting observations or receipts stop the merge.

Joining a folder includes its local `exposure.sqlite3` when present. The combined history retires the older writers. Check `incomplete_shared_history`, `unresolved_older_looks` and the counts before resuming work. Preserve unresolved inputs for investigation.

For an earlier 0.8.4 managed pair (formats 4 and 5), use `upgrade` in place of `create`. Obtain `$known` from an independent record of the **current** checkpoint SHA-256. Hashing a suspect backup cannot establish that it is current. Keep the original pair offline. This upgrade is one-way.

During this offline upgrade, Jarvis also reads the original register ID and reservation digests from each enrolled journal's `shared_history` table, when present. This helps recover the order of earlier imports. Reconcile all original local folders, even if an earlier import said it was complete. A bare register can lack the information needed to distinguish a later use from a previously undisclosed one.

```powershell
python -B -m kit.history upgrade --register $active --authority $witness --expected-witness-sha256 $known --latest $latest
```

Plan for two full copies of the digest data and an extra index in the active copy. Allow space for transaction journals, migration, backups and retained originals. First reads and changes verify the full history. Repeated reads in the same process can reuse checks of unchanged files. The active register, checkpoint and latest marker must all remain accessible.

Use the same pair in each participating client and worker. These example settings apply only to the current shell.

```powershell
$env:JARVIS_EXPOSURE_FILE = $active
$env:JARVIS_EXPOSURE_AUTHORITY = $witness
```

The files share a history ID. Both must agree on the looks, evidence digests, study receipts, registered folders, reservation ownership and standing marks. Every comparison checks the positions and reservation digests of all enrolled folders.

Each reservation advances the writer's position and a second folder's position when available. Adding a folder or merging an older history advances an existing member's position when there is one. This happens in one SQLite transaction across the active file, its checkpoint, latest marker and the participating positions. The writer then records the reservation in its own journal before handing over the observations. If the second step fails, the reservation remains spent. The participating positions must be writable. The files require SQLite's DELETE journal mode. Allow space for transient rollback journals, indices and comparison work.

If a folder moves, retain its journal, jobs and position file together. With the old location absent, run `join` with the current active register, checkpoint and the new folder path. Jarvis checks the original identity and records the new location. A second live folder claiming the same enrollment is refused. If other clients see a missing member, finish reconnecting the original or confirming the move first. Do not create a replacement position file.

An active register requires the writer protocol introduced in 0.8.4. The 0.8.5 plugin uses that protocol. Older study inserts on an enrolled journal fail. An older program may report `no such function: jarvis_history_writer_084`. Open the enrolled copy with the current writer. Older readers can still inspect their original copies. Older software running against a separate, unregistered store can never be fenced by a local setting. Keep such clients out of the active workflow.

## Retain a history reference

If a backup can replace every local file together, keep an independent reference. It covers the selected register's identity and ordered reservations through the moment you take it. Later reservations are allowed. A different register, a shortened history or a different reservation within that sequence will fail the check, even when the totals match.

1. Stop writers. Verify the original register and reconcile every known writer. From the plugin directory in a clean shell, use absolute paths. For an enrolled history use the `history_anchor` returned by a successful full `audit`. For an ordinary shared register with its checkpoint, run the following command. It reads existing files only.

   ```powershell
   $snapshot = python -B -m kit.history anchor --register $active | ConvertFrom-Json
   if ($LASTEXITCODE -ne 0 -or -not $snapshot.history_anchor) { throw 'History check failed.' }
   $reference = $snapshot.history_anchor
   ```

   The same command with `--authority $witness` reads an enrolled register. Use the full audit for journal and job checks. Keep the returned reference outside any backup you may restore. Never replace it with a value from a suspect copy.

2. Set `$env:JARVIS_HISTORY_ANCHOR = $reference` in the host process alongside the original register settings **before** starting Jarvis. For the portable bridge, pass `--history-anchor $reference` with `--register` for each session. A blank or malformed reference stops verification. Reconnect the original files and reference if a check fails.
3. Refresh the reference from the verified originals after new work, while the previous reference is still available. Keep the latest separately. A reference cannot detect lost work **after** its last reservation. It cannot identify another writer that was never included. Use `--expected-commit` for an exact managed snapshot, including changes beyond reservations.

Read `history_check` together with the grade. `verified` means the selected register supports independence. `anchor_supplied` tells you whether the host also provided the separate reference. `uncertain` means there is insufficient evidence. `invalid` indicates a conflict such as overlapping observations. Both withhold validation. An opening or validation made under the reference check requires it again for current support. Restoring the original evidence allows reassessment without rewriting the historical decision.

A saved interpretation retains the scope and whether the reference was required in its `history_check`. A separate checksum in the same decision detects loss or alteration of a single field. Current readers calculate the status again. The host supplies the reference independently of a study's settings file.

Supply the reference **before freezing the holdout**. This records the requirement in the study too. If the reference first appears at validation, losing both the scope and its checksum can make the decision resemble an older record. A local checksum cannot establish that an entire record is current.

Without an independent reference the usual local checks still run. They can support a validation within the selected register even after a complete, internally consistent rollback. If a restore is suspected or a writer is missing, treat the result as exploratory until you reconcile it.

## Recovery

After a suspected restore, keep clients closed and preserve all versions. Compare the history ID and enrolled folders with a separately retained inventory. The `status` command checks the shared files, positions and journal reservation digests. For an offline comparison with actual studies and jobs, use `audit` and supply **each enrolled records directory exactly once**, as in the example above. The operator must have access to these copies before activating any access policy. The audit only looks at study and job records in the folders explicitly named. It neither reopens a holdout nor clears a conflict.

At a clean shutdown, save the `commit_id` returned by `audit` outside the backup. After restoring that snapshot, repeat the audit with `--expected-commit $lastCommit` to compare against this independently retained value. The ID changes on new work. A mismatch requires investigation. An audit without the ID can only check the copies available to it.

- After interruption, reopen the correct files and repeat the interrupted operator command with the same arguments. A committed reservation remains spent even if the study ended unexpectedly.
- For an interrupted dataset search, retry its original request with the same `operation_id` and unchanged input data. Jarvis reuses the reserved job ID, finishes any missing receipt and clears its pending start file after saving the job. A conflict requires checking the original request. Changing the request or the ID starts a separate decision.
- If the active register is lost or older than the independently retained checkpoint, preserve it for comparison and run the following command with a **new, unused** output path.

```powershell
python -B -m kit.history restore --authority $witness --output $recovered
python -B -m kit.history status --authority $witness --register $recovered
```

Use the recovered active copy only after checking its history ID, counts and consistency against the latest trusted evidence. A stale checkpoint is unsuitable for recovery. If the checkpoint itself is missing, reconnect or restore its verified current copy. Do not choose the shorter history because it seems usable. If the latest marker is lost, reconnect the original current marker. Do not create a new one to clear the error.

- A restored journal missing studies or jobs known to the checkpoint remains blocked. Restore its current records or join a separate empty folder, retaining the full history of used observations. The checkpoint holds digests. Original results, approvals, rows and files still need their own backups.
- Before using enrolled copies, reverting to untouched originals is possible. After new looks, the original copy is incomplete. Keep all newer reservations and use a current reader for any further research. Never resume old and new writers in parallel.
- A current marker can reveal a restore of both central files, all positions and all journals. If the marker was also restored, a surviving journal or an independently retained audit ID may still reveal the loss. If every trace and every comparison point is restored together, no local check can reconstruct the missing observations. A history that was never supplied also remains outside the check.
