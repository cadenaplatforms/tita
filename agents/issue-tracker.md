# Tita issue tracker

Manage tickets and specs in `cadenaplatforms/tita` using `gh`. Use an explicit repository so commands from a fork checkout reach Tita. The examples below use these shell variables.

```sh
repo=cadenaplatforms/tita
api="repos/$repo/issues"
```

## Classify an issue

| Dimension | GitHub mechanism | Tita convention |
| --- | --- | --- |
| State | One triage label | Use exactly one state from the table below. |
| Category | Native issue Type | Give every triaged issue one of Bug, Feature, Task or Spec. |
| Priority | Native organization Priority field | Use Urgent, High, Medium or Low when assigned. Leave an undecided priority unset. |
| Area | `area: <module>` labels | Tag each known affected module at creation or during triage. |

### State

| Label | Apply when |
| --- | --- |
| `needs-triage` | A maintainer needs to evaluate the ticket. This is the intake state. |
| `needs-info` | Progress depends on information from the reporter. |
| `ready-for-agent` | The work is fully specified and an agent can implement it without further input. |
| `ready-for-human` | The work needs a human. This is the default for a Spec. |
| `wontfix` | The maintainer has decided against doing the work. |

When moving a ticket, remove its previous state and add the next one in the same edit. Preserve its area labels. “AFK-ready” means `ready-for-agent`.

### Category and priority

Use **Bug** for unexpected behavior, **Feature** for new user-facing functionality, and **Task** for chores or operational work. A **Spec** is an umbrella for changes delivered through Bug, Feature or Task sub-issues. Implement the children. The organization also exposes a Research type. The four types above match the Persona Lab guide adopted for Tita.

Use the native Priority field for ordering. Its visibility is limited to organization members. The GitHub defaults `bug` and `enhancement` and any `priority:` labels are outside this classification scheme.

### Area

| Label | Scope |
| --- | --- |
| `area: skill` | Skill instructions, reference routing and slash-command behavior under `skills/last30days/`. |
| `area: engine` | Python research engine, source adapters, ranking and rendering under `skills/last30days/scripts/`. |
| `area: mcp` | Go MCP server and its engine integration under `mcp/`. |
| `area: last30days-core` | Rust library in `rust/crates/last30days-core/`. |
| `area: last30days-cli` | Rust command in `rust/crates/last30days-cli/`. |
| `area: plugins` | Host plugin manifests and marketplace packaging. |
| `area: ci` | CI workflows and the scripts that enforce CI checks. |

Apply several areas when the change spans modules. For example, a change to both Python ranking and the skill’s report instructions gets `area: engine` and `area: skill`. Leave the area open if the affected module is still unknown. For a new module, create an `area: <module>` label in color `5319e7` with its scope in the description. Check the live catalog with `gh label list -R "$repo" --limit 200 --json name,description --jq '.[] | select(.name | startswith("area: "))'`.

## Everyday commands

Set `number` to a Tita issue number. For multiline text use `--body-file -` and supply the body through stdin.

```sh
gh issue create -R "$repo" --type Bug --label needs-triage --title "..." --body-file -
gh issue view "$number" -R "$repo" --comments
gh issue list -R "$repo" --state open --label needs-triage
gh issue edit "$number" -R "$repo" --remove-label needs-triage --add-label needs-info
gh issue edit "$number" -R "$repo" --add-label "area: engine"
gh issue comment "$number" -R "$repo" --body-file -
gh issue close "$number" -R "$repo" --comment "..."
```

Read a ticket's Type with `gh api "$api/$number" --jq .type.name`. To change it, use `gh api -X PATCH "$api/$number" -f type=Task` (substitute the intended Type).

Read Priority with `gh api "$api/$number/issue-field-values"`. To set it, use the issue node ID and the single-select option ID from the table.

| Priority | Option node ID |
| --- | --- |
| Urgent | `IFSSO_kgDOAuQTeg` |
| High | `IFSSO_kgDOAuQTew` |
| Medium | `IFSSO_kgDOAuQTfA` |
| Low | `IFSSO_kgDOAuQTfQ` |

```sh
issue_node=$(gh issue view "$number" -R "$repo" --json id --jq .id)
gh api graphql -f iid="$issue_node" -f oid="$option_node" -f query='
  mutation($iid:ID!, $oid:ID!) {
    setIssueFieldValue(input:{issueId:$iid, issueFields:[{
      fieldId:"IFSS_kgDOAabz9g", singleSelectOptionId:$oid
    }]}) { clientMutationId }
  }'
```

## Specs and implementation tickets

These workflows govern “spec this” (`to-spec`) and “break it into tickets” (`to-tickets`) in Tita, including when a skill uses those phrases. Each workflow has its own approval. Keep drafts in chat until approved. A correction calls for a revised draft and fresh approval.

### Publish an umbrella Spec

1. Show the exact title and full issue body in chat. Include the problem, proposed solution, implementation decisions and scope exclusions. Show the proposed state, known areas and any proposed priority.
2. Wait for the maintainer’s explicit approval of that draft.
3. Create exactly one issue with Type **Spec**, the approved areas, and `ready-for-human` unless the maintainer approved another state. Set priority only if approved. This step creates the umbrella alone.
4. Read back its number, URL, Type and labels, plus priority if set. Report the verified link and classification.

### Attach implementation tickets

1. Draft the entire graph in chat. Show every child’s title, full body, Type, state and known areas. Show which tickets can start immediately and which tickets each remaining one waits for. Include any proposed priorities.
2. Wait for explicit approval of the graph.
3. Create the approved children, apply their classifications, and attach each to the umbrella as a native sub-issue. Record each blocker as a native GitHub dependency on the **blocked** ticket.
4. Read back the umbrella’s children and each child’s parent, classification and blockers. Check the reverse blocking links against the approved graph. If a command fails partway through, inspect the live graph and add only the missing issues or relationships.

For a parent and child, the sub-issue REST endpoint takes the child's numeric database ID. For a dependency it takes the **blocking** issue's numeric database ID. Obtain those IDs from the issue endpoint. Issue numbers belong in the URL.

```sh
child_id=$(gh api "$api/$child" --jq .id)
gh api -X POST "$api/$parent/sub_issues" -F sub_issue_id="$child_id"

blocker_id=$(gh api "$api/$blocker" --jq .id)
gh api -X POST "$api/$blocked/dependencies/blocked_by" -F issue_id="$blocker_id"

gh api --paginate "$api/$parent/sub_issues" --jq '.[].number'
gh api "$api/$child/parent" --jq .number
gh api --paginate "$api/$blocked/dependencies/blocked_by" --jq '.[].number'
gh api --paginate "$api/$blocker/dependencies/blocking" --jq '.[].number'
gh api "$api/$child" --jq '{number, html_url, type: .type.name, labels: [.labels[].name]}'
```

“Publish to the issue tracker” means create a Tita GitHub issue. “Fetch the relevant ticket” means read the issue and its comments.
