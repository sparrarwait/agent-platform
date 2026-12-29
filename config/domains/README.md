# Domain files

One file per domain, to become the one place each fact about that domain is written.

Each file holds the domain's purpose and principles, and says which parts, agents, roadmap items and
decisions call it home. A thing has one home, and a test fails until anything new has one: add it to
the right list under `owns:`. For now these are references: what a part does, and why
a decision was made, stay where they are until the pages are made from these files.

The roadmap is grouped from these files: an item sits under the domain that lists it in `owns: roadmap:`
(B287). `roadmap/items.yaml` gives only the order the domains start in.

`gateway.yaml` also holds the cards from the Gateway trial, which the local model reads.

Settings that code enforces, such as what each agent may reach, stay where code reads them.

A decision that no learning page explains goes under `owns: left_out:` in place of `decisions:`, with
its plain name, under one of the reasons in `learn/plumbing.yaml`. The learning area's "Left out" list is
made from these lines.

A file may also explain its domain: `explains:` (what each part does, doesn't, what happens when it fails and
where its code is), `today:` and `history:` (each decision in one line) and `depends_on:`. A test holds a file
that has `explains:` to covering all of it. Only Local model and harness does so far.

The repository is public, so the owner's own ideas and test cases are never written here.
