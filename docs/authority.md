# Access decisions and signed approvals

`kit/authority.py` decides whether an action may happen and checks approvals signed outside Jarvis. `kit/gate.py` asks it at every point where Jarvis starts work, reads data, answers or exports. Without a policy nothing is asked and a reviewer is a typed name, which every approval says with `approval_identity: unauthenticated_local`.

## What this can and cannot do

Code running as the same operating system user cannot prove who a person is. It also cannot stop that user from editing files, changing environment variables, setting the clock back, restoring an older signed policy or skipping this module.

The module does three things. It checks statements signed outside Jarvis with keys Jarvis never holds. It denies when anything is missing. It gives every action one decision point. Isolation, key custody and the identity provider belong to the host and the fund. The names in a request are claims that the host must supply. They must never come from the model or from a tool argument.

## Modes

| Mode | When | What happens |
|---|---|---|
| `local` | Neither variable below is set, and the state folder has no [mark](#the-mark-in-the-state-folder) | Today's single-user workflow. Every answer is labelled `unauthenticated_local`. Tiers T1, T2 and T3 are off. |
| `governed` | Either variable is set, even to an empty value | Everything is denied unless a current grant covers it. A broken policy denies everything and never returns to local mode. |

- `JARVIS_POLICY_FILE` is the absolute path of the policy. Its signature is the same path with `.sig` added.
- `JARVIS_POLICY_SIGNERS` is the absolute path of an OpenSSH allowed-signers file naming who may sign policies.

Set both in the environment that starts Jarvis. Keep both files where the Jarvis user can read but not write them. Neither path may pass through a link. Signature checks need `ssh-keygen` from OpenSSH 8.1 or later on `PATH`.

`authority.describe()` says in plain words which mode is active and what is off.

## What the host sets

Set these in the environment that starts Jarvis. A tool argument, a request or an `.env` file cannot replace them. A missing or empty value denies.

| Variable | Meaning |
|---|---|
| `JARVIS_PRINCIPAL`, `JARVIS_SERVICE`, `JARVIS_DESK`, `JARVIS_PURPOSE` | Who is asking, through what, for which desk and why |
| `JARVIS_WORKSPACE`, `JARVIS_WORKSPACE_DATA_CLASS` | The name of the state folder in the policy (`workspace:NAME`) and the data class of its notes, ideas and briefs |
| `JARVIS_DESTINATION` | Where answers go, such as `chat:desk` |
| `JARVIS_DECISIONS_DIR` | Absolute path of the folder with signed decisions |
| `JARVIS_EXPORT_DIR`, `JARVIS_EXPORT_DESTINATION` | The only folder that files may be written to, and its name in the policy, such as `file:reports` |
| `JARVIS_EXPOSURE_FILE` | The shared exposure register. A holdout is refused without it |
| `JARVIS_APPROVED_BUILD`, `JARVIS_LIMITS_FILE`, `JARVIS_ALERT_DIR` | Optional, also without a policy. See [Withdrawals and monitoring](standing.md) |

The person who runs Jarvis should not be able to write the policy, the signers file, the dataset registry or the decisions folder.

A policy decides what Jarvis gives out. It does not close a data file for other programs of the same account. A [custodian](custody.md), which is a second Windows account, does that for a holdout.

To start using a policy:

1. Without a policy set, run `python -m kit.gate setup --state FOLDER`. It creates `authority.sqlite3` there and prints its `history_id`. A folder that has the [mark](#the-mark-in-the-state-folder) of an earlier policy is refused: remove the mark first. With `JARVIS_EXPOSURE_FILE` set it also creates the register.
2. Add `collection` and `data_class` to every dataset registry entry that may be used. An entry without both is refused, with the same answer as a dataset that does not exist. The bundled examples have collection `jarvis-examples` and class `synthetic`.
3. Sign the policy with that `history_id` and set the variables above.

Ideas, drafts, approvals and orders made before the policy do not say who wrote them. They can be read but not approved, ordered or run. Save them again under the policy.

## The mark in the state folder

A program that nobody told about the policy would run in local mode. So the first call that a policy allows leaves the file `policy-mark.json` in the state folder. It says that a policy governs the folder, since when, and the SHA-256 of the policy file. It holds nothing of the policy itself.

A program without a policy setting that finds the file refuses every tool, command, worker and review page that reads or writes records. The reason code is `policy_required`, in the answers of the research jobs and of the memory tools too. It looks at every call, so a program that is already running stops as well.

- **When it is written:** only when the policy and its signature are valid, the policy names the decision history of this folder, and a grant allows the call. A broken or expired policy, a refused call and a policy for another folder leave nothing. No tool can create or remove the mark, so no chat can lock you out.
- **A new policy** replaces the digest and keeps the date. If that cannot be written, the older mark stays and serves as well.
- **An expired or broken policy** changes nothing. The folder stays closed until there is a valid one or you remove the mark.
- **A folder that cannot be written** and has no mark is refused under the policy with `mark_unavailable`.
- **The folders below it**, `personal/<key>` and `research/<key>`, are closed too if a program is started on one of them.
- **A damaged mark** counts like a whole one. The next allowed call writes it again.
- **A copy or backup** made after the mark is closed too. One made before it is not.

To use the folder without a policy again, take both policy variables out of the environment and run this at the computer:

```
python -B run.py --state FOLDER remove-policy-mark --by "YOUR NAME" --reason "WHY"
```

Jarvis records who, why and what the mark said in the journal, and then removes it. If the file cannot be deleted, a second entry says that the mark stayed. While a policy is set the command is refused. `run.py` is not part of the Claude extension, so you need a checkout of the same version for it.

**Limits:** versions of Jarvis from before the mark do not know it and open the folder as before. Update every program that uses the folder. The mark stops a wrong setting, not a person: whoever can write in the folder can delete the file, and then nothing is recorded.

## The policy file

The issuer signs the exact bytes of the file:

```
ssh-keygen -Y sign -f ISSUER_KEY -n jarvis-policy-v1 policy.json
```

Every field below is required and no other field is accepted. The names are placeholders. Jarvis ships no users, approvers, limits or grants.

```json
{
  "schema": "jarvis-policy/1",
  "version": 1,
  "issuer": "ISSUER",
  "not_before": "2027-01-04T08:00:00Z",
  "expires": "2027-01-11T08:00:00Z",
  "history_id": "32 lowercase hexadecimal characters from history_identity(db)",
  "approved_tier": "T1",
  "users": [{"principal": "PERSON", "desks": [], "purposes": [], "data_classes": [], "actions": [],
             "resources": [], "destinations": [], "tier": "T1"}],
  "services": [{"service": "SERVICE", "desks": [], "purposes": [], "data_classes": [], "actions": [],
                "resources": [], "destinations": [], "tier": "T1"}],
  "data": [{"data_class": "CLASS", "desks": [], "purposes": [], "actions": [], "resources": [],
            "destinations": [], "tier": "T1"}],
  "grants": [{"grant_id": "ID", "principal": "PERSON", "service": "SERVICE", "desk": "DESK", "purpose": "PURPOSE",
              "data_classes": [], "actions": [], "resources": [], "destinations": [], "tier": "T1",
              "not_before": "2027-01-04T08:00:00Z", "expires": "2027-01-05T08:00:00Z",
              "policy_version": 1, "issuer": "ISSUER"}],
  "authorisations": {"run_study": "ROLE", "expose_holdout": "ROLE", "publish_result": "ROLE", "rely_on_result": "ROLE"},
  "signers": [{"principal": "PERSON", "roles": ["ROLE"], "keys": ["ssh-ed25519 PUBLIC_KEY"]}]
}
```

- `history_id` names the one decision history this policy accepts. Run `setup(db)` first, read the identity with `history_identity(db)`, then sign the policy with it.
- `approved_tier` is `none`, `T1`, `T2` or `T3`.
- Names are lowercase ASCII and match exactly. Only the name in a resource may have capital letters. Wildcards, paths and look-alike letters are refused.
- Resources are `workspace:NAME` or `collection:NAME`. Destinations are names such as `chat:desk` or `model.fund.example:443`, never full web addresses.
- Times are UTC and end in `Z` or `+00:00`.
- A grant carries the version and issuer of the policy that contains it. Reissue every grant when the version changes.
- One key may belong to one person only.
- A policy that lists an unknown or permanently prohibited action is refused as a whole.

A request must pass every layer: the user's entitlements, the service's grants, the restrictions on each data class, the approved tier, and one task grant that covers all of it. Grants are never added together. A tier is a ceiling and adds no permission.

If a policy ties a collection to a data class, requests for that collection must name that class.

To revoke something, sign and install a new policy. It is read again for every decision, so the next call sees it. While the policy and its signature are being replaced, a call can be denied because the two do not match yet.

## Signed decisions

Four decisions are separate, and each has its own signature namespace.

| Action | Namespace |
|---|---|
| `run_study` | `jarvis-run-study-v1` |
| `expose_holdout` | `jarvis-expose-holdout-v1` |
| `publish_result` | `jarvis-publish-result-v1` |
| `rely_on_result` | `jarvis-rely-on-result-v1` |

Lifting a withdrawal is signed as `rely_on_result` with subject kind `lift`. The optional policy field `approved_build` names the only build that may make new studies and conclusions.

```json
{
  "schema": "jarvis-decision/1",
  "id": "32 lowercase hexadecimal characters, never reused",
  "principal": "PERSON",
  "role": "ROLE",
  "action": "run_study",
  "subject_kind": "work-order",
  "subject_sha256": "64 lowercase hexadecimal characters",
  "scope": {"desk": "DESK", "purpose": "PURPOSE", "data_classes": [], "resources": [], "destinations": []},
  "decision": "approve",
  "issued": "2027-01-04T09:00:00Z",
  "expires": "2027-01-04T17:00:00Z",
  "reason": "Why, in the signer's words"
}
```

`decision` is `approve` or `decline`. The signer runs `ssh-keygen -Y sign` with the namespace for that action, on a machine and key that Jarvis cannot reach.

An approval works once, for one exact item, within its scope. The signer cannot be the item's author, its requester or the person running the action. That comparison ignores case and spaces. It can only compare the names it is given, so authors must be recorded with the same IDs the policy uses.

When one is missing, the refusal names the action, `subject_kind` and `subject_sha256` to sign for. The host saves the document as `ACTION-SUBJECT_SHA256-NAME.json` in the decisions folder with its signature beside it as `.json.sig`. Jarvis looks there itself. A file for the item that cannot be read or verified stops the action, because it may be a refusal.

| Subject | Kind | Covers |
|---|---|---|
| `run_study`, and `expose_holdout` for a holdout study | `study` | Order, brief, method, each dataset with its version, hash, labels, split and partition, the frozen training receipt, validation criteria and costs. One execution |
| `expose_holdout` for `freeze-training` | `freeze` | The training run with its result, and the holdout partitions |
| `publish_result` | `export` | The command and the exact saved record |

A later decision about the same item replaces an earlier one. If two carry the same time, the refusal wins. Jarvis knows about a refusal only after `record_decision` or `decide` has seen it.

Old typed approvals can be shown with `legacy_approval`, labelled `unauthenticated_local`. They never satisfy a signed authorisation.

## Long operations

Open a `Session` for the operation and call `recheck` before releasing rows, using a cached result, returning a result and exporting. Each call asks again about the original action, every approval used so far and the next step. An approval that expires during a study therefore stops the study.

One run approval covers one execution: the tool or command step, then one engine step in the same session. Attempting the engine step uses it up, even if the step is denied or the study fails. A second run needs a new signed decision. So does every other authorisation, each time.

A later refusal stops an operation that is already running. A later approval does not.

## History

`setup(db)` creates the append-only tables and gives the history a random identity. Call it from code that is allowed to write. It does not repair a history that has lost a table. Nothing else creates anything. The log holds identifiers, digests, reason codes and times. It never holds request text, reasons or data.

In governed mode, pass a prepared connection to every decision. Without one, permission checks still work but leave no log entry, and actions that need a signature are denied. A log failure turns a governed permission into a denial. An approval already used by that call stays used.

Signed decisions are used or recorded only in the history the policy names. A second history, or a new one made after the old file was deleted, has another identity and is refused with `history_not_accepted`. Starting a new history therefore needs a newly signed policy. The issuer should first ask what happened to the old one, because approvals and holdouts used there will look unused.

**Limit:** a byte copy or a restored backup of the same file keeps its identity and forgets every use since the copy was made. Someone who can edit the file can also copy the identity into another one. Jarvis cannot detect either. Only a store outside the Jarvis user's control closes this. The triggers prevent accidents, not deliberate edits.

## How the product asks

- One operation covers one tool call, command or page request. It asks about the call, about each dataset when rows are read, about each saved result, and once more before the answer leaves. Answers are held in memory until then.
- A dataset's collection and class are looked up in the registry each time. A run is judged by the datasets it used.
- Lists, searches, recall, the daily briefing and the evidence view leave out what the request may not use. Each of their answers and errors ends with one fixed sentence: "This answer covers only what this request may use. Other records may exist." Tools give it in `coverage_note`, `run.py journal` on its first line. It is there every time, so it does not show whether something was left out. A direct question about a hidden record gets the same answer as an unknown ID.
- `run.py journal` leaves out event numbers, because a gap would show that hidden events exist. An issue keeps its number, which `resolve` needs.
- The register of attempts is counted in full, whoever asks. If a request may not know of everything that may count for a family, it gets no number and no decision. `assess-family` answers HOLD, recall does not show the result as validated, and a new `validated` is refused, all with one fixed text. The text does not say what is closed or how much.
- An idea whose protocol names a final holdout that the request may not use is closed with its drafts, approvals, orders, studies and declared work. It looks like an unknown ID. It stays open to a person who is its only author. An idea that was declared distinct from it is shown without its ID, so `profile_sha256` cannot be recomputed from that answer. If somebody else saves an idea with the same hypothesis, the register joins the two without a word to either.
- A family with a typed name is open only to a request that may know every attempt in the workspace. Any other answer could confirm the name of a closed family.
- `link-attempts`, `note-attempt` and `declare-attempts` treat a closed ID like an unknown one. They keep the person the host names in `by` and the whole identity in `host_identity`.
- An answer never says flatly that something was not studied. It says "no study that this request may use", whether or not another study exists.
- `server.py configuration` needs its own permission and none for the model provider. It calls nobody and shows no key.
- Before an answer leaves, Jarvis looks for run, idea and declaration IDs in it. A run on data the request may not use stops the answer, even if the feature that read it forgot to ask.
- A required step that is refused ends the operation, also when the code around it catches the error.
- `engine.operate` needs the open operation as `session`. A call without it is refused.
- Recall runs archived code only with a grant for `boundary:run_archived_code`. Without it, such a finding is `unavailable`.
- Engineering, recipe checks, external traces, the legacy order path, `demo.py` and the colleague preview are off under a policy. No grant turns them on.

A new tool, command or boundary needs an entry in `_registry()`. Without one it is denied under a policy, and `behavior_tests/test_gate.py` and `tests/test_gate_mcp.py` fail. One that leaves records out also goes in `gate.FILTERED`. A command must put its result through `gate.covered`.

## Limits

- Data classes do not combine freely. The policy rules of each class must allow every collection in the request, and a collection listed under a class needs that class in the request. So a person cleared for two collections in different classes may get only one of them in a mixed list or recall. The fixed sentence says that this can happen, not that it did. Ask about each one separately.
- For the same reason nobody can assess, or record as validated, a research family with studies on collections of two such classes. Give collections that belong to one line of research the same class, and separate people by collection.
- The fixed text about a family shows that something in it, or in the workspace when the family has a typed name, is closed to the reader.
- An idea that only its studies link to closed data stays visible with its wording. Its text is classified with the workspace.
- A saved reflection is one document. It is refused to anyone who may not use every run it mentions. Its counts and event numbers cover the whole journal.
- The numbers of issues, human reviews and lessons count every event in the journal. Two of them far apart show that others exist.
- Free text is not classified. A note that quotes a restricted number has the class of the workspace.
- Tool names and descriptions are visible without a permission.
- The exposure register counts looks by everyone. A repeated holdout therefore shows that somebody used the same data.
- Refusals and uses are found by the names in the decisions folder. If the host does not deliver a refusal, Jarvis does not know of it.
