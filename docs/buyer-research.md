# Buyer Research Agent
Could a jacket manufacturer be a buyer for finished aramid sewing thread? This recorded walkthrough uses a fictional company and synthetic source pages.

## Recorded decision for SYN-001

| Step | Evidence and decision |
| --- | --- |
| Read the homepage | The company says it cuts and sews flame-resistant station jackets. The homepage leaves the thread material unknown. |
| Follow the product link | The agent chooses the product page as the most likely place to identify the thread. It verifies the sentence “All seams of the station jacket are sewn with meta-aramid sewing thread.” against the saved page. |
| Decide whether to follow up | The agent stops with a `worth_contacting` judgment. The current supplier, purchasing intent, flexibility on thread brand, and annual thread volume remain unknown. |

**Suggested follow-up:** Who supplies the meta-aramid sewing thread for the station jacket SJ-2 today, and are you open to a second source?

The offline replay used the saved pages and decisions and made **zero network requests and zero model calls**. The figures below are from the original synthetic run.

| Resource | Recorded usage | Per-run limit |
| --- | ---: | ---: |
| External reads and searches combined | 2 | 6 |
| Model calls | 3 | 8 |
| Elapsed time | 13.5 s | 180 s |
| Estimated cost (USD) | $0.036 | $0.50 |

## Evaluation
In a separate evaluation on 40 held-out companies, the agent matched 33 reference labels. It identified one prospect labeled worth contacting that the fixed workflow missed. The agent used 210 model calls across the evaluation, compared with 37 for the fixed workflow.

[Return to the runnable RFQ demo](../README.md)
