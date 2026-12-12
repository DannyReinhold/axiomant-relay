# Recorded planning scenario

This is an authored replay fixture, with the following simulated discussion.

**Operator:** At the lending desk I want to register a physical copy, look it
up, and lend or return it. We have an empty repo.

**Planner:** I will start with the pinned Vernac scaffold. Does one catalog
entry represent one copy? Are borrower management and due dates in scope?

**Operator:** One entry per physical copy. An opaque borrower reference is
enough. Keep deadlines, fines and deployment for later.

**UX expert:** Give staff one lookup entry point. Show identifier, title and
state before offering exactly the next available mutation. Handle unknown
copies and stale submissions explicitly. Ensure keyboard operation and
visible focus.

**Security expert:** Use server-side staff authorization for mutations,
protect form submissions, and keep borrower references out of displayed data
and failure messages. Verify these requirements in the desk ticket.

**Planner:** Use Catalog for registration and lookup, Lending for loan
transitions, and Desk for UI and application delegation. Keep the bootstrap
separate because the test and model workers need a reproducible compiler.
Once the scaffold exists, ask a read-only code-analysis worker for actual
source and test paths before assigning file policies.

The approved replay output is [tickets.json](tickets.json). The experiment
uses its stable ticket and criterion IDs across variants.
