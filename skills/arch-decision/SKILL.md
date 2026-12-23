---
name: arch-decision
description: Use when a design or code choice looks doubtful against ARC-1 to ARC-5 or is costly to reverse, such as a new service or datastore, a module reaching into another, business logic outside the domain, vendor types in a port, or synchronous calls between bounded contexts. Puts the choice to the user and records the answer.
---

# Architecture decision check

1. State the doubt: the choice, the ARC item it strains, a credible alternative,
   and the cost of reversing it.
2. A breach of a REQUIRE or PROHIBIT is not a decision to take: fix it. No record
   or override permits it (NRM, Inheritance).
3. Otherwise ask the user before building it, with your recommendation. In Review
   mode, report it and edit nothing. In an autonomous run, follow the run's stop
   rules.
4. Record the answer as ENG-7 says, under `docs/adr/`, status proposed, including
   the options rejected and why. Check open PRs before taking a number.
5. If the answer departs from a PREFER or AVOID, the project also needs an entry
   in `.claude/rules/overrides.md`. That is a harness edit: ask for it.
