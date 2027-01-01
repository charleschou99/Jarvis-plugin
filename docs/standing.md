# Withdrawals, checks before a run, monitoring and incidents

Jarvis tells nobody, trades nothing and restarts nothing by itself. It writes down what happened, stops its own use of what is withdrawn, and says what a person has to do.

The commands here are `python run.py --state FOLDER COMMAND`. The installed Claude bundle has no `run.py`. Use a checkout with the same `JARVIS_STATE_DIR`.

## Withdraw or suspend

```text
withdraw dataset DATASET_ID --by NAME --reason WHY [--suspend] [--caused-by NAME] [--lifted-when WHAT]
withdraw method MODULE_OR_SHA256 ...
withdraw configuration SHA256 ...
withdraw build SHA256 ...
withdraw run RUN_ID ...
standing [ITEM_ID]
lift-standing ITEM_ID --by NAME --reason WHY
```

Nothing is changed or deleted. The entry is added to the journal, and a result keeps its hash. From then on, everything that rests on the item says so: the study runs, the holdout run of a frozen training run, ideas from a discovery with that model configuration, conclusions, lessons, reflections, briefings and views, also those saved earlier. Such a result stays readable. It cannot be concluded on, frozen, exported or counted as support, and no new study starts on the item. Other work goes on. `standing ITEM_ID` lists all it reaches and what cannot be followed, such as a copy made outside Jarvis.

The lists of datasets and ideas show it too. An idea is marked when the discovery run it came from or the method it would run is withdrawn.

A validated result keeps its record when other holdouts of its family are withdrawn. Its note then says how many are no longer in good standing, and whether it could still be validated now. Under a policy a cause you may not know gets one fixed sentence without a number.

A dataset is recognised under every ID that holds the same data. A dataset that shares only some rows may be used. `preflight`, the study result and every later reading of it say that it shares rows with a withdrawn one. Jarvis knows that once both were split. A method is recognised by its module name, its own hash, or the hash of any program file that a study ran.

Lifting needs a person who neither recorded nor caused the item. Without a policy the names are typed and marked `unauthenticated_local`. Jarvis compares them without case, accents, order, initials, look-alike letters and a login such as `aortiz` for Ana Ortiz, and refuses when in doubt. Somebody who gives a wholly different name is not recognised. Under a policy the lift also needs a signed `rely_on_result` decision with subject kind `lift`.

A withdrawal does not make a used holdout new and removes no attempt.

Each entry leaves a digest in the exposure register. When an older journal is put back, nothing in it counts as support until each missing entry is recorded again with `withdraw ... --replaces ITEM_ID`. Keep the [optional history checkpoint](history.md) independent of the journal and register backups. It detects a restore that lacks later reservations or withdrawal marks. Without a surviving checkpoint, restoring all the evidence together can look complete.

If an entry about a withdrawal cannot be read, it is unknown what it withdrew, so nothing in the journal counts as support. `run.py standing` names the entry. Restore the journal from a backup, or record the withdrawal again with `--replaces` and that name, for example `entry-3`.

## Before a run

`preflight ORDER_ID --dataset-id ID [--partition holdout]` answers whether a study may start, and changes nothing. The same checks run before every study. Each is `ok`, `failed` or `not checked`, with a reason. `preflight` also fails a check if the method or the rules installed now would refuse the work order, or if a frozen holdout lacks the record of its opening. One that failed stops the study before a row is read.

- A source file that is not the registered one is `failed`. A source file that is gone is `not checked`, because a study uses the rows recorded at the split.
- `JARVIS_APPROVED_BUILD` names the only build that may make new studies and conclusions. `preflight` prints the digest of the running one. It covers every file of the installation with the calculation of `release/checks.py digest`, except the folders `.git`, `.github`, `.claude`, `.codex`, `var`, `tests`, `behavior_tests`, `docs`, `clients` and `release`, compiled copies in `__pycache__`, and notes and settings directly in the root (`*.md`, `.env`). Records in a state folder inside the installation do not count, but code there does. Keep your own data and settings files outside the installation or in `var`. A checkout and the Claude bundle hold different files and so have different digests.
- A policy can require it with an optional field `"approved_build": "SHA256"`.
- Under a policy a refused start uses up the signed decision. Run `preflight` first.

## Monitor

`monitor [--days N]` and the tool `jarvis_monitoring` count failed and denied calls, refused and aborted studies, blind disagreements, exposure conflicts, results that no longer verify, missing sources, unknown model revisions and run time. They change nothing. `monitor` exits with 1 unless everything is within limits.

Jarvis has no limits of its own. `JARVIS_LIMITS_FILE` names a file with yours:

```json
{
  "schema": "jarvis-limits/1",
  "window_days": 30,
  "metrics": {
    "blind_disagreements": {"limit": 0, "owner": "ROLE", "response": "What to do.", "suspend": {"kind": "method", "subject": "paired_event_change"}}
  },
  "tell": ["ROLE"],
  "drill": {"restore the approved bundle by its digest": 60}
}
```

A limit is the largest allowed share, from 0 to 1. For `run_time` it is seconds. A missing limit, owner, response or window, and a count of nothing, read `not set`. A source that cannot be read, a file with a mistake and a clock behind the newest record read `unknown`. Everything must be `within limits`, with no open alert, before `boundary:rely_on_result` is allowed under a policy. No feature uses that step yet. Without a policy nobody records denied calls, so monitoring is never complete there.

`record-alerts` writes one alert for each breach and, with `JARVIS_ALERT_DIR`, one file in that folder. It suspends what `suspend` names. Have the host run it on a schedule, since Jarvis does not run by itself. It exits with 1 and lists what failed when an alert or its file could not be written, and tries a missing file again next time. An alert holds IDs and counts. It stays open until `acknowledge-alert ALERT_ID --by NAME --reason WHY`. That lifts nothing. The metric still reads `breach` and still blocks position use. The same breach alerts and suspends again only when something counts that did not count at that moment, or when the limit is stricter. For `run_time` that is a new study slower than the limit. What is already suspended or withdrawn is not suspended a second time.

## Incidents

```text
incident open KIND SUBJECT --by NAME --reason WHY
incident show INCIDENT_ID
incident step INCIDENT_ID --by NAME --reason WHAT_WAS_DONE [--affected ITEM ... --outcome DECISION]
incident close INCIDENT_ID --by NAME --reason WHY
```

Opening suspends the item, lists everything it reaches with the place and time of each export, and lists the roles from `tell`. Closing needs an outcome for every affected item. The suspension stays until somebody lifts it.

## Recovery drill

```text
python -B release/drill.py --bundle clients/claude/jarvis.mcpb --sha256 DIGEST [--limits FILE]
```

It works in temporary copies with made-up data. It plants a wrong method, shows that it is detected, traced and blocked, restores exactly the bundle with this digest, and checks the journal, old results, revoked grants, attempts, looks at data, and that an opened holdout stays used. It prints the seconds of every step. Take the digest from the release record and not from the file.
