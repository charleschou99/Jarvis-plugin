# Research graph and memory

Ask what is known about a subject, what contradicts it and what is still open, and get records with IDs. Note a question, draw a connection, keep an excerpt of a chat, correct it, and forget it. This is contract `jarvis.memory/1`.

- **Research** is made again from the stored records for every answer. It says `recorded`, never `verified`, and runs no stored code. For modeled portfolio execution costs, the reader checks the saved inputs with the bundled calculation and withholds unsupported amounts. `jarvis_recall` does the full check. A study on invented data says so in its label and its text, and so do its conclusions and gaps. `supports_conclusions` describes whether the record is in order. It cannot establish whether the data is real.
- **Personal** items belong to one owner and workspace. They are read fresh for every answer and lie in no index or log.

Two people with the same research records see the same research and only their own items.

## Tools and commands

| Tool | Does |
| --- | --- |
| `jarvis_graph_search(text?, kinds?, market?, since?, until?, states?, evidence?, limit?)` | Finds nodes by words, whole words first, then the newer. Without text it lists the newest. |
| `jarvis_graph_expand(ids, relations?, depth?, limit?)` | Nodes, their neighbours up to 3 steps away, and every edge among them. |
| `jarvis_graph_explain(id)` | The source, standing and neighbours of a node or edge. A note with its full text. |
| `jarvis_graph_connect(start, end, limit?)` | The shortest chains of up to 6 steps. |
| `jarvis_research_gaps(limit?)` | What is still open. `search_to_report` is a [search on your own data](research-jobs.md#a-search-on-your-own-data) that ended with a passing experiment: only its report compares it with the later periods, so the graph never shows their numbers. The gap closes when an idea names the search in its evidence plan. |
| `jarvis_graph_view(ids? or the filters of search, limit?)` | The interactive view, with a list for clients that cannot draw it. |
| `jarvis_list_memory(status?, limit?, before?)` | The person's items with their versions, the last created first, up to 50 or `limit`. A correction does not move an item. `before` is the `item_id` of the last one seen. A text that was cut has no version: `jarvis_graph_explain` gives all of it with the version and the earlier texts. |
| `jarvis_suggest_memory(operation_id, kind, key, value, about?, source?, said_by?)` | A model proposes an item. With `said_by: person` a question or an excerpt that the person asked to keep is saved at once. |
| `jarvis_link_records(operation_id, start, end, relation, said_by, note?)` | A link: saved if the person said it, otherwise suggested. |
| `jarvis_decide_memory(operation_id, item_id, version, decision)` | `confirm` or `dismiss` a suggestion. |
| `jarvis_correct_memory(operation_id, item_id, version, value)` | New text for an item. |
| `jarvis_forget_memory(operation_id, item_id, version)` | Erases an item for good. |
| `jarvis_memory_settings(operation_id?, mode?)` | Shows or changes the mode. Without arguments, `note` also names the folder of the records. |

A panel or script gets the same answers from the command line. The arguments are one JSON object on standard input, or nothing:

```text
echo '{"text": "momentum"}' | python -B graph/service.py search
```

Actions: `search`, `expand`, `explain`, `connect`, `gaps`, `view`, `items`, `suggest`, `link`, `decide`, `correct`, `forget`, `settings`, `set_mode`, `layout`, `layouts`, `save_layout`, `delete_layout`. The arguments are those of the tools, and an argument that does not exist is refused. `layout(name?)`, `layouts()`, `save_layout(operation_id, value, name?)` and `delete_layout(operation_id, name)` keep arrangements of the graph: `positions` as `{node ID: {x, y, pinned}}`, `filters` and `view` as `{x, y, zoom}`, and no text. A position of a node that does not exist for this person now is not saved, and `note` says how many those were. The command always prints one JSON answer and ends with exit code 0, also when it refuses.

## The answer

Every answer has all of these fields. What does not apply is null.

| Field | Holds |
| --- | --- |
| `contract`, `build`, `binding`, `mode` | The version of this format, the running code, the owner and workspace, the memory mode |
| `operation` | For a change: `operation_id`, `outcome`, `replayed`. For forgetting also `not_reached` and `also_in`, the IDs of other items with the same text |
| `graph` | `nodes`, `edges`, `total`, `shown`, `truncated` |
| `chains` | For `connect`: `nodes`, `edges`, `records_only`, `warnings` of each chain |
| `item` | The changed item, or for `explain` the explanation: `node` or `edge`, `source`, `standing`, `neighbours`, and `memory` for a personal item |
| `items`, `settings`, `layout`, `gaps` | The answer to the action of that name. `set_mode` answers in `settings`, `layouts` in `layout` as `names` |
| `total` | How many items or gaps there are in all |
| `missing` | What could not be read, also a damaged file or item of personal memory and a forgetting that is not finished. For a damaged item the line gives the ID and the version with which `jarvis_forget_memory` removes it, never its text |
| `not_in_good_standing` | The IDs of studies that are withdrawn, suspended or otherwise not in good standing and that this answer names outside `graph.nodes` |
| `error` | `code` and `message` |
| `note` | What a reader has to know about this answer |

In the source checkout, `docs/graph-contract` holds examples, made by the real service from synthetic data. Refuse a contract with another number, see `incompatible.json`.

**Nodes** have a `kind` (`idea`, `study`, `decision`, `conclusion`, `lesson`, `dataset`, `method`, `market`, `job`, `experiment`, `formula`, `memory`), a `state`, an `evidence` value, `supports_conclusions` with `why_not`, and a `source`: the call that opens the original record. `role` is `training`, `holdout` or null for a study; null means unknown and counts as held out. A confirmation study has the role `holdout` and says "Confirmation study" in its label. A study with an open or accepted objection of a [reviewer](study-path.md#the-reviewer) says so and does not support conclusions. The text of the objection is not shown. A conclusion recorded as validated names its [grade](study-path.md#grades). `outcome` says how a study, job or experiment ended: `ok`, `failed`, `interrupted`, `running`, `refused` or null. `ok` for a job does not mean that it found a candidate. `blind_check` says what came of an independent calculation of a study: `agreed`, `disagreed`, `accept_primary` or `reject_primary` if a person decided, `unreadable`, or null if there was none.

Jarvis writes no number of a holdout result here. Numbers are also withheld from every study that uses the rows of a holdout, whatever the idea. Numbers are never compared with those of a holdout, because the choice of what is withheld would tell them.

For a study that was given out for an independent calculation, these are withheld: the study itself, studies on the same rows with the same method and settings, and studies whose numbers all match, sample size included. Other studies on the same rows keep their numbers. If the issued study cannot be read, all numbers of its idea and of its dataset are withheld. A withheld result is compared with nothing: no `repeats` link, and `contradicts` only for opposed conclusions. **Known limit:** a study on nearly the same rows as an issued blind study, for example one row more, is a study of its own and shows its number, as `jarvis_recall` does. **Known limit:** a holdout number that somebody typed into an idea, a brief, a hypothesis or a job objective appears as written, as it does in `jarvis_get_profile` and `jarvis_research_status`.

A node says itself if its study is not in good standing. If an answer names such a study elsewhere, in a personal item, a link or a text, `not_in_good_standing` holds its ID and `note` says how many there are.

Sentences of Jarvis hold no ID and no words of others, except quoted in “ ”. A warning of a chain points to a place: `nodes[1]`. If a contradiction joins two studies of a chain, the chain names it, whatever else joins them. What a model wrote and the person confirmed says so: "Written by a model, confirmed by the person."

**Edges** have a `basis`: `record` (written by Jarvis at the time), `computed` (worked out now), `person` or `model` (an opinion). An opinion has relation names of its own and changes no record. If the other end of a link is gone, the edge stays and its `detail` says so. The ID of a link is its `item_id`.

Texts in lists end after 500 characters with `…`. `total` counts only what this person may see now. An answer holds at most 1000 edges, and `truncated` says if there were more.

**What stays when there is no room for all:** first the nodes asked for, then a contradiction of each of them with both studies, one record not in good standing, further contradictions, and further records not in good standing. `explain` orders its lists in the same way. If there is no room for both studies, `note` says that there is a contradiction. Of the places left, what the person said or confirmed gets at most a third and other records the rest, and one side may use what the other does not need. Suggestions come only into free places. This holds for `search`, `expand`, `connect`, `gaps` and `view`. `note` counts what was left out.

Search looks at the words of nodes. A word that stands only in the note of a link is found with `jarvis_list_memory`.

**Chains** share their places in the same way and are then ordered by length. If chains of records exist but the shown ones all hold something withdrawn, the last place goes to the shortest one without. At equal length, chains of records come first, then confirmed links, then fewer withdrawn records. `note` says if no chain does without an opinion or a withdrawn record. A chain shows how records belong together, not that one causes another.

**Gaps** are worked out, never written by a model: `untested_idea`, `training_only`, `withdrawn_support`, `open_contradiction`, `holdout_without_conclusion`, `job_without_candidate`, `unfinished_attempt`, `open_question`, `suggestion_waiting`. Each names the tool that would address it. None proposes to open a holdout. Paused ideas, and ideas that Jarvis refuses today as outside finance, are left out. So are ideas whose note about priority cannot be read.

- `training_only`: the present revision has a result in good standing, and none from a holdout. Not shown if the latest conclusion is `unsupported`.
- `withdrawn_support`: nothing in good standing is left. The studies were withdrawn or suspended, are all damaged, or an independent calculation disagreed and nobody accepted the result. The text says which.
- `holdout_without_conclusion`: a holdout study ended and no conclusion was recorded since. The text says nothing about its result.
- `untested_idea`: the present revision has no study. The text says if an earlier one was tested.
- `open_contradiction`: one for each idea, with the count, until a later conclusion covers it.

**Known limits:** a job folder that somebody deleted leaves no trace here. A reason that was written for one idea and quotes the holdout of another is shown. When the record of a holdout and its entry in the index are both damaged, a study on the same rows can show its own number.

## Modes

| Mode | What the person tells the model to save | What a model proposes | Reading |
| --- | --- | --- | --- |
| `temporary` | refused | refused | nothing personal is returned |
| `manual` | saved, except a `summary`, which is refused | refused | yes |
| `suggest` (at the start) | saved | waits for the person | yes |
| `automatic` | saved | small display preferences are saved, the rest waits | yes |

The mode belongs to the person, not to one chat. It holds in every chat and client of this owner and workspace until it is changed. In `temporary` an answer does not say whether something is saved.

A `summary` is always the words of a model, also after a correction. So it waits also when the person asked for it, and in `manual` it is refused. A `preference`, `correction` or `priority` in the person's words goes through `jarvis_remember`. `jarvis_review_research(conversations=...)` works in `manual` too: the caller states that the person gave the excerpts. They are listed and can be forgotten.

A chat may choose any mode up to the highest one. Only the person at the computer changes the highest one:

```text
echo '{"operation_id": "1", "highest": "automatic"}' | python -B graph/service.py set_mode
```

Choosing a mode counts as a decision of this person. Afterwards `import-notes` is refused, because it would replace the setting without saying so.

Forgetting works in every mode. A paused idea stays paused in every mode.

## Forgetting

`forget` erases the text from the files of personal memory, with its earlier versions and the copies that Jarvis made of it. What stays is a mark without text, so that a repeated request does not bring it back. A link to a forgotten item stays: that end becomes `forgotten:` with a random number, and `detail` says so. It cannot erase chats, what a provider keeps, backups, or research records that repeat the text. The answer lists this in `not_reached`. If Jarvis is stopped in the middle, the next request finishes the work, also one that only reads. Until then the text can still be in a file, but no answer shows it.

A `correction` whose key and scope belong to a saved preference is the next value of that preference, not a second item, and the same holds the other way round. The item keeps its `kind`. Study search and the daily review still list what was said as a correction. A correction keeps the earlier texts until the item is forgotten: `earlier` counts them and `explain` shows them with their dates. A suggested preference, correction or priority loses them when it is confirmed. Layouts lose the IDs of a forgotten item. A forgetting cannot be finished while a file is locked, read-only or damaged. Then the list leaves the item out and `missing` says so. The older tools, such as `jarvis_list_preferences` and `jarvis_daily`, show no personal text but the priorities until it is done, and say why. If `daily.sqlite3` or `reflection.sqlite3` itself is damaged, `jarvis_daily` gives no briefing: it names the file and says what to do.

A `version` comes with each item. A change with an older version is refused with `changed`: read the item again.

## Error codes

| Code | Meaning |
| --- | --- |
| `invalid_request`, `invalid_json`, `too_large`, `unknown_action` | The request cannot be used. The last three come only from the command. |
| `unknown_id`, `unknown_item` | No such node, edge or item exists here now |
| `changed`, `operation_conflict`, `forgotten` | Read the item again; use a new operation ID; what this request made was forgotten |
| `mode_refuses`, `mode_too_high`, `too_many` | The mode or a limit does not allow it |
| `identity_invalid`, `storage_unavailable`, `internal_error` | The host's settings, the files, or Jarvis itself failed |
| `switched_off` | An access policy is configured, or `JARVIS_GRAPH=off` |
| `policy_required` | An access policy governs the records, and this program was started without it. See [the mark](authority.md#the-mark-in-the-state-folder) |

No message repeats what a person wrote.

## Settings for the host

| Setting | Effect |
| --- | --- |
| `JARVIS_GRAPH=off` | Starts Jarvis without these 13 tools and the view. Everything else stays as it was, and nothing saved is lost. Of the command, `settings` and `set_mode` still work, so that nobody is stuck in `temporary`. A value other than `on` or `off` is refused. |
| `JARVIS_TOOLSET=research` | Offers five research tools and none of these. |
| `JARVIS_PRINCIPAL`, `JARVIS_WORKSPACE` | Whose items these are, see [research jobs](research-jobs.md#settings-for-the-host). |

With an access policy all of this is refused.

## Not verified

The view was drawn in a local stand-in for a host of MCP Apps, not in ChatGPT, Claude or Cursor. The separation of people is no protection against somebody who can open the files.

## Findings of the discovery agent

The discovery agent searches invented data for patterns. Its claims, trials and questions can stand beside your research records in the graph. This is off until you name its folders at the computer, up to eight, separated by `;`:

```powershell
$env:JARVIS_DISCOVERY_MINDS = "D:\minds\first;D:\minds\second"
```

Set it where the program that starts Jarvis sees it, then start that program again. The extension settings of Claude Desktop have no field for it.

- Jarvis only reads the file `records/graph.json` that the agent writes there (contract `jarvis.discovery/1`). It runs none of the agent's code and writes nothing into the folder. A file with one wrong field is refused as a whole, with one line in `missing`.
- The IDs begin with `discovery:`. New kinds are `belief`, `trial`, `look`, `observation`, `question`, `explanation` and `discovery_run`. New relations are `rests_on`, `counts_for`, `counts_against`, `requires_new_evidence`, `near_to`, `noticed_in`, `led_to` and `calculated_as`. A client that does not know one shows it as a plain node or connection.
- **Nothing there supports a conclusion**, counts as a study or an attempt, or approves anything. The data is invented, so a claim says nothing about a market.
- These nodes have the field `verdict`, and the label repeats it in words:

| `verdict` | Meaning |
| --- | --- |
| `worth_looking_at` | It held in its tests, after allowing for all tests so far. Not more |
| `plain_habit` | It held in its tests, but it is only a plain habit of one column |
| `held_habit_unchecked` | It held, and nobody checked whether it is such a habit |
| `tests_agree_so_far` | For an explanation: the tests fit it so far. Others may fit too |
| `unsupported`, `inconclusive` | It did not hold, or nothing can be said |
| null | Not a claim, or not known now |

- While the agent works, its file can be behind its records. Then everything except what was withdrawn is `outdated`, and no verdict and no number is shown, and of the texts only the names of the claims and what a model asked or noticed, because a new trial can change what the rest means.
- Findings never take a place from your research or your notes: they fill what is left of `limit`. The same holds for chains in `connect`, unless you ask about a finding. The note counts those left out. Ask with `kinds`, for example `belief`, to see them alone.
- Everything from the file is quoted, with who wrote it according to the file.
- `jarvis_research_gaps` lists what the agent left open, after everything else: `belief_unchecked`, `belief_needs_evidence`, `question_unanswered`.
- Another owner or workspace sees nothing of it. Your own notes and links to a finding stay in your memory; forgetting them changes nothing in the agent's folder.
