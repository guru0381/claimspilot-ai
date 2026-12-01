# Product brief: who controls the flow

This brief answers three product questions about ClaimsPilot AI and records the decision that
followed: control points are configuration, set per client and per risk.

1. Do the people using it want control over the flow?
2. Is there any stage where stopping for a manual approval makes sense before going on?
3. If so, should that be the same for every carrier?

Short answers: yes, at four points; no, not the same for every carrier.

## What carriers already do

The copilot is entering a workflow that is already built around configurable human control.

- **The claim lifecycle has named stages.** A ClaimCenter claim moves from first notice of loss
  through coverage verification, triage and assignment, investigation, reserving, payment and
  closure. Guidewire describes the product as governing "the entire claims lifecycle" from intake
  to closure ([Guidewire ClaimCenter](https://www.guidewire.com/products/claimcenter)).
- **Money is gated by authority.** Each user has authority limits for reserves and payments. A
  payment above the user's limit is not executed; it is held pending approval by someone with
  the authority. The ClaimCenter Admin API exposes authority limits as a configurable object
  ([AuthorityLimit schema](https://docs.guidewire.com/cloud/cc/202511/apiref/generated/Admin%20API/schemas/AuthorityLimit)).
- **The carrier configures the routing.** Assignment rules, workflow states and timers are set by
  each carrier against its own claim data. Two carriers on the same platform do not have the same
  approval paths.
- **Work is tracked as activities.** What an adjuster has to do next is an activity on the claim's
  workplan, and a claim cannot be closed while required activities are open.

So "who must approve what, above which amount" is not a new idea the copilot introduces. It is
how the system of record already works, and each carrier has already answered it differently.

## What the platform vendor says about agents

Guidewire's Agentic Framework, launched in 2026, is positioned on the same point. Its chief
product development officer has said that an agent having access is not the same as an agent
having free rein, that before deployment a carrier should define who owns the workflow, what
the agent may do and where human review or approval is required, and that decisions which are
highly subjective or carry significant financial or regulatory consequences should not be the
agent's to make
([The Fintech Times interview](https://thefintechtimes.com/guidewire-on-putting-ai-agents-inside-core-insurance-workflows/)).
The same interview makes the counterpoint that matters for product design: if a step gets faster
but creates more review or rework elsewhere, the process has not improved.

Regulators frame it the same way. The NAIC model bulletin on insurers' use of AI, adopted in
December 2023, expects a written governance programme and documented oversight of AI systems
that support decisions affecting consumers, and ties claims use to the unfair claims settlement
practices rules
([NAIC announcement](https://content.naic.org/article/naic-members-approve-model-bulletin-use-ai-insurers)).

## Who wants which control

| Person | What they want to control | What they do not want |
|---|---|---|
| Adjuster | The facts the analysis is built on, and the coverage position before anything is drafted from it | To click "approve" on every low-value, clear-cut claim |
| Claims supervisor | Large losses, adverse positions and fraud referrals; visibility when the tool degrades | To be a bottleneck for routine work |
| Claims operations or compliance lead | Where the line sits for the whole organisation, by line of business and amount, and proof of who decided what | A vendor's fixed idea of how much autonomy is right |

## Where a manual step earns its place

A control point is worth its cost when an error there is expensive to undo and a person is the
right judge. Four places meet that test. The fifth already existed.

| Control point | Why here | What the person can do | Sensible default |
|---|---|---|---|
| Intake screening | Text addressed to an AI was found in the file. Someone may be attempting fraud | Continue without the withheld text, or stop | Alert |
| Facts of loss | Every later step is built on these. A wrong cause of loss produces a confident, well-cited, wrong analysis | Correct the facts; the search and analysis then use the corrected version | Automatic, except for carriers new to the tool |
| Coverage position | The judgement with financial and regulatory weight. It decides whether a reservation of rights is proposed | Confirm, or overrule with a reason. The overruled analysis stays on file | Approval when the position is adverse or unsettled, or the loss is large |
| SIU referral | Referring an honest customer is costly; so is missing fraud | Confirm, or decline with a reason | Supervisor approval |
| Proposed activities | Nothing is recorded on the claim without a person | Approve or reject each one | Approval, always |

## What was deliberately not built

- **A gate after every step.** Eleven approvals per claim is the review burden the vendor warns
  about. Steps such as retrieval and citation checking have nothing for a person to judge.
- **Switching off activity approval.** Some carriers will ask for straight-through processing of
  low-risk actions. It is refused for now: the guideline in this project says a licensed adjuster
  approves every recommended action, and a product that can be configured out of its own safety
  claim no longer has one.
- **Letting the model decide when to ask.** Whether a claim stops is decided by rules over
  structured signals, so a carrier can read the rule and predict the behaviour.

## What was built

A **workflow profile per client** (`config/clients/*.toml`, editable in the Workflow screen by a
supervisor). For each of the four control points a profile holds rules with:

- a **mode**: automatic, alert, or approval by a named role;
- a **condition**: line of business, estimate above an amount, coverage position, confidence
  below a threshold, flags present, or a model fallback during the run.

Rules for a stage are alternatives and the strictest match wins, so "any adverse position needs
an adjuster" and "anything over $25,000 needs a supervisor" compose without special cases.
A profile also holds **alert rules** that notify a role without stopping anything.

Three profiles ship, to show the range:

![Control points by client](diagrams/control-points.png)

When a review stops, the work done so far is stored. When the person decides, the review resumes
from that point: no model call is repeated, the decision is recorded with who, role, time and
reason, and anything the person changed is marked as theirs on the result.

## What each profile costs and buys

Measured by `claimspilot eval --suite controls` on the 34 labelled claims, offline rules baseline,
approving every control point unchanged:

| Profile | Reviews that stop for a person | Stops per claim | Wrong "covered" positions never shown at a coverage checkpoint |
|---|---|---|---|
| Northgate Specialty (conservative) | 100% | 2.15 | 0 of 1 |
| Harborline Mutual (balanced) | 67.6% | 0.76 | 1 of 1 |
| Quickline Direct (fast track) | 5.9% | 0.06 | 1 of 1 |

How to read it:

- The conservative profile catches the one unsafe error and pays for it with more than two stops
  on every claim.
- The balanced profile does not catch it. That error is a confident "covered" on a $5,300 claim,
  and the balanced rules only stop adverse positions and large losses. A confidence threshold
  would be the natural rule, but the baseline's confidence is not calibrated, so it is not used.
- The balanced profile still stops two reviews in three, because the baseline over-predicts
  coverage issues. With a model that is right more often, the same rules will stop fewer.

These are the numbers a carrier should look at when choosing a profile, and the reason the choice
is theirs.

## How it is shown to someone new

A first-time visitor is not an adjuster and will not read a console. The overview page says what
the product does in one sentence and shows the steps in order, with the sign-off points marked.
"Try a claim" then runs one of four claims chosen to show one thing each: a routine claim that
runs straight through, a claim that stops for a signature before an adverse position, a claim
that meets the fraud referral criteria, and a file with an instruction planted for the AI. The
visitor can switch client and run the same claim again, which is the quickest way to see that
the amount of control is configuration. The console stays one click away for anyone who wants
the detail.

## Open questions

1. **Calibrated confidence.** A "stop when unsure" rule is the most useful one and needs a
   confidence score that means something. That requires a model run and a calibration check.
2. **Try before you save.** Show a supervisor how many of last month's claims a rule change would
   have stopped, before it takes effect.
3. **Timers and escalation.** A checkpoint that waits too long should escalate, as activities do
   in the claims system.
4. **Profiles per line of business.** Conditions can already filter by line; carriers may prefer
   separate profiles.
5. **Low-risk straight-through actions.** Revisit with evidence: which activities are approved
   unchanged every time, by whom, and how quickly.
