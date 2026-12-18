# Error budget policy

The service has two SLOs, defined in `slo/slo-demo.yml`: 99.5 % of requests to `/work` succeed, and 99 % of them are
answered within 100 ms, each over a rolling 30 days. The error budget is what each objective leaves: 0.5 % of
requests may fail (about 3.6 hours of total outage in 30 days) and 1 % may be slow. The Error budget row of the
dashboard shows how much is left; the rules record it as `slo:period_error_budget_remaining:ratio`.

The burn-rate alerts warn early: a page means the service is spending its budget fast enough to lose 2 % of it in
an hour or 5 % in 6 hours, so someone acts now; a ticket means 10 % in a day or in 3 days, so it is fixed within
working days (`docs/runbook.md`). This policy acts on the balance. It applies to each SLO on its own, and when the
two are in different states, the stricter one applies.

| Budget left | State | What the team does |
|---|---|---|
| More than 50 % | Normal | Ship at the usual pace. Handle pages and tickets as they come. |
| 50 % or less | Caution | Find out what spent the budget and act on it. |
| 25 % or less | Slow down | Reliability work comes first; only safe changes ship. |
| 0 % | Freeze | Only fixes ship until the budget recovers. |

## At 50 % left: caution

- The on-call engineer writes down, in the team's channel, what spent the budget: which alerts fired, when, and how
  much each failure cost (from the dashboard and the alert log).
- The next planning meeting reviews it and decides whether any fix moves up the backlog.
- Risky changes (database schema changes, dependency upgrades, settings that touch every request) need a written
  rollback plan before they ship.

## At 25 % left: slow down

- Only changes that improve reliability, or that can be rolled back within minutes, ship.
- At least one engineer works on the biggest cause of budget spend until it is fixed.
- Releases go out in working hours, and someone watches the burn-rate panels for an hour after each one.

## At 0 %: freeze

- Feature releases stop. Fixes, security patches and rollbacks still ship.
- The freeze ends when the budget is above 0 % again over the rolling 30 days, or when the cause is fixed and the
  fix has run for a week without spending budget faster than the objective allows (a burn rate of 1 or less).
- A postmortem with actions and owners is written within five working days.
- The SLO itself is reviewed. If users were not hurt, the objective may be wrong: change it by pull request in
  `slo/`, with the reason, rather than ignoring this policy.

## What still counts

- Failures caused by a dependency count against the budget: users saw them all the same.
- Planned maintenance counts unless users were told in advance and the SLO's window excludes it in writing.
- The service owner may pause the policy for an incident that is understood and being handled; the reason goes into
  the postmortem.

The objectives are reviewed every quarter against what users report and what the budget was spent on.
