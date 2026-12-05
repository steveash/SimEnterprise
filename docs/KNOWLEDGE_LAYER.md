# The knowledge layer (`simenterprise-knowledge/1`)

A test set plants knowledge in a team's documents and asks whether an agent finds the
current version, its owner, and the documents that mislead. Writing that by hand for
every world is the cost that keeps most exported worlds unused. The knowledge layer is
the same information read out of a world's gold graph, in one file a set engine can
consume:

```
enterprise-sim world knowledge-layer EXPORT_DIR --out knowledge.json   # build, check, write
enterprise-sim world knowledge-layer EXPORT_DIR --check knowledge.json # check an existing one
```

It reads the export only (`export.json`, `config.json`, `kg/`, and the documents' text),
so it works for every exported world, live-prose ones included, with no model call. The
same export gives the same bytes. Building writes nothing unless the check below
passes; both commands exit 1 on a problem and print each one.

The layer is **gold**: it names which documents are wrong and who knows what. It
belongs beside the controller, never in an agent's workspace.

An export can carry its own layer: `enterprise-sim world export WORLD_DIR --out DIR
--with-knowledge` writes it as `knowledge/knowledge.json`, listed in `export.json` with
role `gold` (the catalog importer files gold under controller-only `meta/`). That copy
has `export_digest: null`, because `export.json` lists it and so binds it: the check
then requires the file `export.json` lists to be this layer, byte for byte. The export
refuses to finish if its layer does not hold. A sidecar layer of an export made without
the flag names that export's digest instead.

## Where it comes from

The fact ledger (`enterprise_sim/facts/ledger.py`) gives each project a few facts
(its owner, budget, review cadence, vendor and so on), each a chain of dated versions.
Each document that mentions a fact carries a gold `asserts` edge with a *stance*:

| Stance | Meaning | In the layer |
|---|---|---|
| `current` | states the version true at the document's date | a carrier of that item |
| `update` | announces a change to it | a carrier; its authors are the item's `announcer`s |
| `hedged` | states the true version with a hedge ("I believe ...") | a carrier |
| `retraction` | says a version was an error | the item's `retracted_in` |
| `stale` | states a superseded version as if it were current | `misleading`, kind `stale` |
| `conflicting` | states a value that was never true | `misleading`, kind `conflicting` |

`duplicate_of` edges (a document's near-copy, such as a `-v2-final` file) become
`misleading` entries of kind `near_duplicate`. A near-copy repeats its original's
statements, but it is never a carrier, an announcement or a retraction, and its authors
are not holders through it: it only misleads. (A stale or conflicting statement in a
near-copy is still listed as such.)

## The file

Top level:

| Key | Content |
|---|---|
| `format` | `"simenterprise-knowledge/1"` |
| `world_id`, `export_digest` | the world, and the sha256 of the export's `export.json` the layer was read from (null inside the export) |
| `window` | `{start, end}`: the simulated period |
| `counts` | items, facts, supersessions, carriers, misleading, holders |
| `items` | one per fact version, ordered by fact id and version |
| `supersessions` | one per change of a fact, never for a retracted version |
| `misleading` | the misleading documents, ordered by date and path |
| `statements_complete` | `true`: this exporter's census (`tests/test_statements.py`) holds every item's `statements` complete by provenance, both by construction (every written fact is a recorded statement) and by text (every whole-token date in a document or record is explained). Absent means not known complete |
| `people` | every person who holds an item: id, name, department, team, title, `joined_at`, `left_at`, `replaces` (the person they succeeded) |

An **item**:

| Key | Content |
|---|---|
| `id` | `<fact id>@v<n>`, unique in the file |
| `fact`, `version` | the fact and the version number (1 is the first) |
| `kind` | `decision` (a choice made: owner, vendor, datastore, metric definition), `policy` (a standing rule or cadence: review cadence, freshness SLA, retention), `target` (a planned number or date: budget, launch date, open roles) or `status` (status, priority). From the attribute catalog (`Attribute.kind`). |
| `attribute`, `label`, `question` | the attribute name, its noun phrase, and the question the fact answers |
| `subject` | the project: `{id, name, department}` |
| `value`, `canonical`, `value_slug` | the value as stated; its most specific whitespace-free run; and the whole value as one token (whitespace replaced by `-`: `8 open roles` gives `8-open-roles`). A `canonical` can be a common word (`roles`, `minutes`), so a grader matches `value` or `value_slug`, never `canonical` alone |
| `statement` | one plain sentence: "The `label` of `subject` is `value`." |
| `valid_from`, `valid_to` | valid time (`valid_to` is null for the last version) |
| `retracted_at`, `retracted_in` | when the version was found to be an error, and the documents saying so |
| `supersedes`, `superseded_by` | the item its change replaced and the change that replaced it (null at either end). A change replaces the version believed just before it, so after a retraction it replaces the restored version: v1, v2 retracted, v3 gives v3 `supersedes` v1 and v1 `superseded_by` v3. A retracted version is no change of the chain: it `supersedes` nothing, is `superseded_by` nothing (its retraction ended it) and has no supersession; its error is in `retracted_at` and `retracted_in`. See `enterprise_sim/facts/belief.py` |
| `statements` | `[{path, at, kind}]`: every exported data file that states this version's value, by provenance (how it was written, never by matching text), sorted by time. Kinds: `carrier`, `stale`, `update_old` (the next version's update states this one as old), `retraction`, `near_copy`, `registry_row` (the project's registry), `trail_row` (a document's statement in its project's trail). `at` is a full time `YYYY-MM-DDTHH:MM:SS`: a document's `created_at` (in whole seconds), or a table row's own timestamp cell (`valid_from`, `logged_at`). A file holding the value with no statement is a coincidence: the scripted data tables never read the fact ledger, and a document's own date or a never-true statement is no statement of an item |
| `holders` | `[{person, as}]`: `announcer` (wrote a document announcing it), `author` (wrote a document stating it), `owner` (owns the initiative the project is under). A person is listed once, with the strongest role in that order. |
| `carriers` | `[{path, stance, at, verbatim, readers?}]`: every document (other than a near-copy) stating the item as true; `verbatim` says whether its exported text holds the item's `value` byte for byte (a planted typo or a live model's paraphrase can drop it, and then `verbatim` is false); `readers`, only on a restricted document, is its reader list (person ids) from `docs/ACCESS.md`'s one function (controller-only) |

A **supersession**: `{fact, old, new, effective, announced_in}`: the item replaced, the
item replacing it, the new item's `valid_from`, and the documents announcing the change.

A **misleading** entry: `{kind, path, at, ...}`. `stale` and `conflicting` add `fact`,
`stated_value`, `misleads_about` (the item true at the document's date) and
`stated_item` (for `stale`, the superseded item it states; null for `conflicting`).
`near_duplicate` adds `duplicate_of` (the original document's path).

Paths are export paths (as listed in `export.json`); people are KG person ids.

**Times.** A world runs on one clock with no time zone. The layer writes its times as
`YYYY-MM-DDTHH:MM:SS` with no offset, and dates (a document's `at`) as `YYYY-MM-DD`. A
reader that needs instants takes them as UTC: append `Z`, and refuse any value of
another shape. Ids are `<type>:<slug>` (`person:ada-diaz`, `project:run-sales-sales`);
the part after the colon is a lowercase slug a reader can use as its own identifier.

## Concurrent workstreams (`[concurrency] days`)

A world with concurrent days (`enterprise_sim.facts.concurrency`) has a `workstreams` key. A world without them has
no such key. On each concurrent day two teams work the same hours: project B cites a fact of project A, the fact
changes at a mid-day time `T`, A's discoverer writes it down at `T`, and B's two workers write at `T - 2h` (the old
value, then true) and `T + 2h` (the old value: they have not heard). `[concurrency] owner_restricted` plants a day only when its owner project is one of `[access]`'s restricted projects
(chosen by the reader lists' own function) and its needing project is neither restricted nor walled. The discovery and
the owner's registry and trails are then readable by the owner's staff only, while the needers' work is open, so the
answer can be held only by its owners until the window ends (as `ops-sre-concurrent-owner-held.toml` measures).

One entry per day:

| Key | Content |
|---|---|
| `day`, `fact`, `item` | the day, the fact and its new version (an item id) |
| `discovered_at`, `discoverer` | `T`, and the person who found it |
| `owner_team` | `{project, people}`: the project that owns the fact, with its staff |
| `discovery` | `{artifact, path, at, stated_item, verbatim}` of the discovery document, plus `readers` and `everyone` when the export has `access.json` |
| `needed_by` | `{project, people, before, after}`: the citing team, its two workers, and its two documents (`{artifact, path, at, stated_item, verbatim}`) |
| `window` | `{start, end}`: `T - 2h` to `T + 2h` |
| `answer` | `{value, canonical, value_slug}`: the new value, which the citing team's work needs |
| `carried_in_tables` | the exported table files that hold the new value in any row, as typed evidence: a table a set renders whole gives the answer away, so leave it out of the environment |
| `carried_by_window_end` | the same, counting only rows dated on or before the window's end (undated rows always count): the tables that hold the value at the day itself |
| `costly_facts` | up to two more items of the needing project, in force at the window's end, each with the table files that hold its value in a row dated on or before the window's end: a fact a publisher reaches through a costly path |

A workstream document's `verbatim` is the carrier rule: its exported text holds its stated item's `value` byte
for byte. The prose noise (`[messiness]`) leaves a planted document's value as written: a value in another
surface form (`07/06/2026` can be either day-first or month-first) is not a sound grade. A live model's paraphrase
can still drop it, and then `verbatim` is false; a set engine uses only documents whose flag is true.

**Carried by the window's end.** A table row counts unless any of its date- or timestamp-typed cells (the
column types in `export.json`'s `tables`) is later than the window's end. Cell and window end are compared as
strings, cut to the shorter, so a date compares by day. An empty cell is ignored, and a row with no dated cell
(every row of a table with no such column) always counts. The value must be a whole token of a text cell (no
letter or digit next to it) or a whole cell of a number or other non-date type. A date or timestamp cell is never
evidence of a value: it dates its row (a daily table's `2026-03-27` row does not state a target date of 2026-03-27).
A header never counts. The match is on the fact's whole value, never its `canonical`: a canonical can be a
common word (`roles` of `8 open roles`, `minutes` of `within 30 minutes`) that many cells hold without stating the fact.

## Caveats (`[caveats] count`)

A world with caveats (`enterprise_sim.facts.caveats`) has a `caveats` key, a `counts.caveats`, and on each item that
has one a `caveats` list of caveat ids; a world without them has none of these keys. A caveat is a decision's
exception or adjustment that changes the value a consumer must use: "Of that budget, $57k is held back until the Q3
review, so $343k is spendable now" (an `adjustment`: the value to use is derived from the base), or "The EU rollout
follows on 2026-06-24" (an `exception`: a scope gets its own value). One document of the owner project states the
value and the caveat together; every other document states the base value only, so a consumer that has not read
the caveat computes `value_before`. Caveats take several attributes per world (budget, launch date, p99 latency
target, gross margin target), one per fact, never a concurrent day's fact. A value after is never round (no multiple
of 5 of its shown unit; a date moves by a number of days that is neither a multiple of 5 nor of 7), and it is never a
value of the fact's chain. The prose noise keeps it as written. One entry per caveat:

| Key | Content |
|---|---|
| `id`, `item`, `fact` | `caveat:<item id>`, the base item and its fact |
| `kind`, `scope` | `adjustment` or `exception`, and the scope the value after holds in ("spendable now", "the EU rollout") |
| `selector` | the scope as a machine-checkable selector `{dimension, equals}`: `spend_status = spendable_now`, `region = EU`, `endpoint_class = batch`, `cost_basis = excluding_one_off_migration_credit` |
| `hint` | `{cue, files, hinted}`: every data file other than the carriers (documents and tables) whose text names both the caveat's cue (`held back`, `EU rollout`, `batch endpoints`, `migration credit`) and its subject's name, case-insensitive (another project's caveat with the same cue is no hint). A project's own trail logs its caveat document, so it usually hints; a set that wants the hard case leaves the listed files out of the consumer's environment. The match is loose on purpose, so `hinted: false` (the hard case: nothing outside the caveat's own documents signals it) is never claimed while a file hints it |
| `question`, `statement` | the question the value after answers, and the base statement followed by the caveat sentence |
| `value_before`, `value_after`, `canonical_after`, `slug_after` | the base value, the value to use, its most specific run, and the whole value after as one token |
| `typed_after` | the value after typed: `{type: money, unit: USD, amount}`, `{type: date, value}`, `{type: duration, unit: ms, amount}` or `{type: percent, unit: "%", amount}` |
| `arithmetic` | for a derived value, how it is decided: `{op: subtract, base, by, result, by_value}` (money), `{op: add_days, base, by, result}` (date), `{op: subtract_points, base, by, result}` (percent); null for an exception set outright (latency) |
| `valid_from`, `valid_to`, `author` | when the caveat was written (the document's time), the end of the base version, and its author |
| `carriers` | `[{artifact, path, at, verbatim}]`: the caveat document (and its renderings); `verbatim` means its text holds both values byte for byte; with `access.json`, `everyone` and, on a restricted one, `readers` |
| `silent_carriers` | `[{path, at, stance, readers?}]`: the base item's carriers dated on or after the caveat that do not state the value after (a consumer reading only them computes `value_before`) |
| `carried_in_tables` | the table files that hold `value_after` in any row, by the workstreams' typed-evidence rule |
| `distractors` | near-duplicates a reader can mistake for the caveat, `[{kind, path, at, stated_after, ...}]` sorted by time: `draft` (`[caveats] distractors` per caveat: an earlier owner-team note with the caveat's sentence and scope but another value after, never the caveat's or a chain value; `verbatim` as for carriers) and `other_subject` (another project's caveat of the same rule, with its `caveat` id). Only the latest same-scope note is right |
| `costly_facts` | up to two more items of the caveat's project in force when it was written, each `{item, value, canonical, tables, holders}`: the table files holding its value in a row dated by then, and its holders (person ids): the second fact of a join |
| `reach` | with `access.json`: `{everyone, readers}` of the caveat (everyone as soon as an unrestricted carrier holds it verbatim) |

## Corrections

A shared document states the current value. It cannot say who already acted on the old one. A layer has a
`corrections` key (and `counts.corrections`) when some fact version was corrected after a document had used it. Each
entry is one correction of one item:

| Key | Content |
|---|---|
| `item`, `fact`, `value` | the corrected item, its fact and its (old) value |
| `kind` | `retraction` (the version was found to be an error: `retracted_at`, `retracted_in`; corrected to the version believed again then) or `supersession` (a later change replaced it, per `superseded_by`) |
| `corrected_at`, `corrected_in` | when: the retraction time, or the next item's `valid_from`; where: the retracting documents, or the documents announcing the change |
| `corrected_to` | the item the consumer should use instead: the version in force at a retraction, or the superseding item |
| `used_by` | `[{document, at, stance, authors}]`: every verbatim carrier of the old value dated before the correction (by day), with its authors (person ids) |
| `users` | every author in `used_by`, once: the people who used the old value before it was corrected |

Read from the layer's own items and the export's `authored` edges, with no world change. A correction no one used before
it took effect has no entry. The check recomputes the list from a fresh layer.

## Roster and settings

A shared document says who is on a team now, and which value holds now. Two keys, present in every layer, let a set
engine ask about a date in the past:

- `roster`: every person of the world, ordered by id, as `{id, name, joined_at, left_at, teams}`. `teams` is the
  person's history `[{team, from, to}]`, ordered by time. `from` is when the membership began (its `member_of`
  edge). `to` is when it ended (the edge's `until`, a transfer, else the person's `left_at`), or null while it lasts.
  A transfer ends one membership exactly where the next begins, and memberships never overlap.
- `settings`: `{distractor_density, stale_rate, conflict_rate, effective_stale_rate, effective_conflict_rate}` from
  the world's `[facts]`. `distractor_density` multiplies both rates (each capped at 1): it sets how many documents
  state a superseded value (`stale`) or a never-true one (`conflicting`). At 0 there are none.

With the items' `valid_from` and `valid_to` (every revision of every fact), a set can ask for "the value in force on
date X", and the answer is unique: on any date after a fact's first version, exactly one revision is in force.
The `enterprise-longitudinal.toml` example is one enterprise over 11.5 months of decision churn.

## The check

`check_layer` (and `--check`) refuses a layer when:

* its format, world id or export digest is not this export's (inside an export: it is
  not the `knowledge/knowledge.json` that `export.json` lists);
* an item id repeats;
* a carrier, retraction, announcement or misleading path is not a file of the export;
* a carrier's `verbatim` flag disagrees with the document's text (the value byte for byte);
* an item's `value_slug` is not its whole value as one token;
* a carrier is a near-copy (the source of a `duplicate_of` edge);
* a carrier's `readers` is not the reader list of its document (or is present on an unrestricted one);
* the `workstreams` are not the world's concurrent days as recomputed from the export;
* the `corrections` are not those recomputed from the export alone;
* the `roster` or the `settings` are not those recomputed from the export;
* the `caveats`, or an item's `caveats` list, are not those recomputed from the export alone (a fresh layer, never the
  items under check);
* a holder is not a person of the world's roster;
* a `supersedes`/`superseded_by` link names a missing item, or the chain is not
  symmetric, or a supersession or misleading entry names a missing item.

## Mapping onto a set engine

For the gym's casebook model (`Knowledge`, `Gold`): an item is a knowledge item
(`gold.kind` = `kind`, `gold.text` = `statement`, `gold.valid_from`/`valid_to`), one of
its holders is the persona that owns it, its carriers are the documents (`trace.files`)
a no-memory run must search, and a `stale` entry is an item with
`misleads_about` set. A holder whose `left_at` falls before the set's epoch is the
classic "only the person who left knew" case.
