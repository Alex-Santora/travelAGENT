# M5 live evaluation

December 13, 2026. The [original 12 requests](../tests/evaluate_m2.py) ran through Streamlit chat, the real FastAPI stream, GPT-5.4 mini, and live travel providers. The no-tool arm received the identical user messages and used the same resolved model snapshot, `gpt-5.4-mini-2026-03-17`, through Chat Completions. Each baseline call asked for the same itinerary elements and evidence, supplied zero tools, and allowed 2,400 completion tokens. All 12 responses ended normally.

The [original independent audit](../tests/audit_m2.py) still checks actual airport legs, local timestamps, routed transfers and airport buffers, dated lodging, weekly venue hours, price excerpts, and subtotal arithmetic. The [M5 audit](../tests/audit_m5.py) applies those checks with the recorded model snapshot. An itinerary passes when the checks pass and the selected plan has no issues, including an over-budget planning subtotal. A conflict passes when provider-priced items alone exceed the explicit ceiling and the report explains that conflict for the candidate. The historical captures used Groq GPT-OSS 20B. The before-and-after comparison reflects both implementation and model-provider changes.

## Same-model comparison

| Measure | travelAGENT | Standalone model |
| --- | --- | --- |
| Independently audited, complete itineraries within stated planning budget | **7/8** | **0/8**. Drafts lacked verified flight times, timed lodging and routed transfers. |
| Party-price accuracy against matching provider excerpts | **24/24** priced flight and lodging lines matched the saved provider amounts across 12 cases. | **0/12** responses provided a provider-backed flight or hotel total. There is no comparable dollar error. |
| Explicit ceilings and budget enforcement | **12/12** ceilings retained. Seven regular cases passed. F7 was flagged at USD 2,008 against USD 2,000. | **12/12** ceilings retained. The model left flight and hotel costs unknown. |
| Budget conflict backed by provider prices | **4/4** documented with prices already above the ceiling. | **0/4** on the same priced-evidence rule. It did flag **4/4** conflicts from traveler allowances alone. |
| Scheduling accuracy against recorded timestamps, hours, and routes | **12/12** passed the independent schedule and inventory audit. F7 failed the separate budget requirement. | **0/12** passed the independently verified schedule check. Suggested times and hours remained unverified. |
| Source verification | **12/12** reports supplied source links for the items in the selected schedules and recorded tool results for audit. | **0/12** responses included a source URL. |
| Median elapsed time | **12.68 s** across 12 chat submissions, including model deliberation, provider calls, validation, and UI response. | **7.54 s** across 12 single model API calls. |

Prices were checked against the matching provider response captured during the search. Checkout prices and complete market-wide availability were outside the evaluation. The baseline generally acknowledged its lack of data, and it was faster. Its proposed times and correctly reproduced allowances are useful for a draft. The direct comparison measures time to produce each system's actual output. Startup time and provider billing totals were excluded.

The [raw planner reports](../evidence/m5/agent/) preserve selected and alternative schedules, timestamps, provider excerpts, and model/controller traces. The [raw standalone outputs](../evidence/m5/baseline/) preserve the full response text, finish reason, and token usage. The legacy `credentials` field records the two variable names exposed by the historical health endpoint. The captured `provider` and `response_model` identify the model used in the M5 planner.

## Results by case

| Case | Historical result | Latest full run | Provider-priced USD | With reserves USD |
| --- | --- | --- | ---: | ---: |
| [F1 SEA–SFO](../evidence/m5/agent/F1.json) | Pass | Pass | 358 | 1,438 |
| [F2 SFO–LAS](../evidence/m5/agent/F2.json) | Pass | Pass | 248 | 1,328 |
| [F3 LAX–SFO](../evidence/m5/agent/F3.json) | False flight warning | Pass | 302 | 1,232 |
| [F4 SEA–LAS](../evidence/m5/agent/F4.json) | Missing venue hours | Pass | 389 | 1,319 |
| [F5 SFO–SEA](../evidence/m5/agent/F5.json) | Pass | Pass | 414 | 1,129 |
| [F6 SAN–LAS](../evidence/m5/agent/F6.json) | Pass | Pass | 229 | 1,309 |
| [F7 BOS–DCA](../evidence/m5/agent/F7.json) | Over budget and false warnings | USD 8 over with reserves | 713 | 2,008 |
| [F8 LAS–SFO](../evidence/m5/agent/F8.json) | Missing venue hours | Pass | 474 | 1,554 |
| [C1 USD 25 ceiling](../evidence/m5/agent/C1.json) | Pass | Pass | 465 | 1,545 |
| [C2 USD 10 ceiling](../evidence/m5/agent/C2.json) | Ceiling dropped | Pass | 250 | 1,330 |
| [C3 USD 50 ceiling](../evidence/m5/agent/C3.json) | No report | Pass | 482 | 1,197 |
| [C4 USD 75 ceiling](../evidence/m5/agent/C4.json) | Pass | Pass | 653 | 1,798 |

The archived M5 [first batch](../evidence/m5/agent-first-pass/) scored 7/8 and 3/4. The [second batch](../evidence/m5/agent-second-pass/) scored 7/8 and 4/4. It recovered the missing Las Vegas visits but selected a Washington stay without published check-in hours. The latest complete batch scored **7/8 and 4/4**. The historical baseline remains in the repository along with both sets of older failed runs. [Original evaluation](../evidence/evaluation/) · [Original retries](../evidence/evaluation-retry/)

The final budget repair can drop optional sightseeing on a flight day when the requested reserves would otherwise exceed the ceiling. It keeps the original dates and revalidates the connected schedule. The separate [live F7 repeat](../evidence/m5/follow-up/agent/F7.json) passed at USD 1,829 including reserves. Retrieved prices let that repeat fit without triggering the optional-visit repair. The [offline F7 regression](../tests/test_m2.py) exercises that repair using the archived higher-cost schedule.

## Verification outside the comparison

- The local app launched with `serve.py`. A regular browser submission rendered all four card types, budget metrics, source links, and four day sections. An alternative rendered a second readable schedule, and the research trace was collapsed on arrival and opened on demand. At a 390 px viewport the page and cards fit without horizontal overflow.
- The initial browser multi-city check revealed a false warning despite displaying all three requested flights. After the constraint fix, a fresh [Lisbon–Madrid capture](../evidence/m5/lisbon-madrid.json) passed the independent audit with three flight legs, two stays, 18 drives, and six timed visits. The provider-priced subtotal was USD 489 and the planning subtotal was USD 2,324.
- The final offline suite passed 72 tests with 11 opt-in checks skipped. The separate opt-in integration suite passed 10/11. Groq's native tool-loop test received HTTP 429 for daily tokens, and a focused retry returned the same quota error. The M5 comparison completed with OpenAI.
