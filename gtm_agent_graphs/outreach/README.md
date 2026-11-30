# Graph 2: Outreach (LangGraph)

Built: phases 3 (cards: Approve / Edit / Skip / Back) and 4a (learning from edits). Design in
[DESIGN.md](DESIGN.md); build plan in
[gtm_agent/future_work/outreach_graph_build_plan.md](../../gtm_agent/future_work/outreach_graph_build_plan.md).
Still to come: background prefetch of the next draft, the weekly scorecard, Cloud Tasks, LangSmith.

    graph.py   nodes: load_rep → pick_leads → draft_next → show_card → ⏸ wait → record → learn → summary
    site.py    homepage → plain text (5 s, ≈4,000 characters, public hosts only)
    draft.py   one Claude call per lead: detail, subject, body
    learn.py   one Claude call per edited draft: updated style notes
    card.py    the Slack card, the working state, the summary
    Runner:    gtm_agent/outreach_runner.py (start, resume on clicks, Slack handlers)

Turns a leadgen table into one email draft per lead (leads with an email only), written in the
rep's own style and personalized from each lead's homepage. The rep reviews one card at a time in
the same Slack thread (Approve / Edit / Skip / ← Back). Every decision is recorded, and every edit
updates the rep's versioned style notes before the next lead is drafted. Nothing is emailed yet.

Measured per job on LangChain's five pillars (volume, usage, quality, time savings, outcomes) plus
cost, with a weekly scorecard for the admin.
