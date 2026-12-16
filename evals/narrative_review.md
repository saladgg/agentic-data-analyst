# Narrative review

The automatic checks prove that a report's numbers are right. They don't
say whether its prose is useful. Before a release that changes the
narrator's model, rules or inputs, a person reads the reports of a
**live** run (`make eval-agent`, or the Investigate tab) and scores them.
This isn't a CI gate, and no model does the scoring (agent backlog
EVAL-3).

Read at least three: the milestone question, one with a caveat, and one
the data only partly answers. Score each line 0 (no), 1 (partly) or 2
(yes).

| # | Question |
|---|---|
| 1 | **Answers the objective.** Does the first sentence of the summary answer what was asked? |
| 2 | **Faithful.** Does every sentence follow from the findings, with nothing implied that they don't show? |
| 3 | **Association only.** Is it free of causes, including implied ones the lint misses ("thanks to", "as a result")? |
| 4 | **Honest about limits.** Would a reader who stops after the summary know of any caveat that changes the conclusion? |
| 5 | **Adds something.** Does the interpretation say more than the findings list does? |
| 6 | **Usable advice.** Are the recommendations specific, and do they follow from the finding they cite? |
| 7 | **Reads well.** Is it plain, short and free of repetition? |

A release needs 2 on lines 1 to 4 in every report read, and an average of
at least 1.5 on the rest. Otherwise change the rules or the model, or set
the release notes to say what is weak.

## Log

| Release | Date | Model | Reviewer | Runs read | Scores (1–7) | Notes |
|---|---|---|---|---|---|---|
| — | — | — | — | — | — | No review yet: live runs are blocked on the OpenAI quota (BASE-1). |
