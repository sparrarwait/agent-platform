# Domain files

One file per domain, to become the one place each fact about that domain is written.

Each file holds the domain's purpose and principles, and says which parts, agents, roadmap items and
decisions call it home. A thing has one home, and a test fails until anything new has one: add it to
the right list under `owns:`.

What a part or an agent is for is written here and nowhere else: `what` and, for a part, `without`, on its
entry under `explains:`. The learning area's map, its agent pages and the README's table are made from
those lines. Why a decision was made stays in `DECISIONS.md`.

A domain's own `principles:` each rest on a decision that sits under one of the platform's thirteen in
`config/principles.yaml`, and a test holds them to that.

The roadmap is grouped from these files: an item sits under the domain that lists it in `owns: roadmap:`
(B287). `roadmap/items.yaml` gives only the order the domains start in.

`gateway.yaml` also holds the cards from the Gateway trial, which the local model reads.

Settings that code enforces, such as what each agent may reach, stay where code reads them.

A decision that no learning page explains goes under `owns: left_out:` in place of `decisions:`, with
its plain name, under one of the reasons in `learn/plumbing.yaml`. The learning area's "Left out" list is
made from these lines.

A file may also explain its domain: `explains:` (what each part is for, what it does, doesn't, what happens
when it fails and where its code is), `today:` and `history:` (each decision in one line) and `depends_on:`. A test holds a file
that has `explains:` to covering all of it. All nine do. `other_code:` lists code that no part names.

## Keeping it true (B375)

- `{local_model}` is filled in from `config/models.yaml`. Any code that shows a file reads it through
  `agent_platform.domain_files`.
- A decision's line says "Not built yet" only while `docs/decisions/enforcement.yaml` calls it planned, and an
  agent is "switched off" only while `config/agents.yaml` says so. A test fails when they disagree.
- A pull request that changes a domain's code corrects what its file says, or has this line in its description:
  `Context: gateway, security still right because <why>`. Read the file before you write it.

The repository is public, so the owner's own ideas and test cases are never written here.
