# M2 checklist and measured results

Compared with [the six-page proposal](M2.pdf), including the architecture diagram. Local runs on December 13, 2026 used Streamlit AppTest, the normal FastAPI streaming service, Groq GPT-OSS 20B and the SerpApi key. All trips below are recommendations. No inventory was held, booked or paid for.

## Scope, components and controls

| M2 item | Status | Implementation and evidence |
| --- | --- | --- |
| One traveler, one domestic city, three to five days, round trip | Demonstrated | [F1](../evidence/evaluation/F1.json) covers one adult, Seattle to San Francisco, March 2–5, 2027. |
| Origin, destination, dates, party, interests, transport, ceiling, clarification and revisions | Partial | [Schemas](../travel/models.py), [date and budget extraction](../travel/request.py), [controller](../travel/agent.py) and [offline chat tests](../tests/test_planner.py). Free-form constraints remain model-dependent. C2 lost its ceiling in the recorded run. |
| One agent, tool calls, candidate state, read-only sources and trace | Demonstrated | F1 records native model actions for interpretation, flight search and assembly. Controller lookups and validation events appear separately. Groq replaces the proposed GPT-4.1 mini. The SDK handles call IDs. |
| Flights, accommodation, airport access in both directions, transfers, local travel, activities | Demonstrated for F1 | [Kiwi](../travel/kiwi.py), [provider adapters](../travel/catalog.py) and [assembly](../travel/journey.py). Kiwi provides party offers. SerpApi supplies dated hotel totals, web discovery and weekly hours. Open-Meteo, airportsdata, Photon, OSRM and Frankfurter provide keyless services. Public transit and final seller fees remain incomplete. |
| Weather-dependent activities | Partial | Live forecast lookup passed. Dates outside the 16-day window are labeled uncertain. Indoor preference during rain has no live end-to-end result. |
| Candidate facts, availability, source links, retrieval timestamps, uncertainty | Demonstrated for selected items | Compare F1 items to their evidence IDs and provider extracts. Weekly hours exclude exceptional closures. A dated published price establishes neither final availability nor booking confirmation. |
| Optimize complete combinations within bounded inventory | Partial | [Optimizer](../travel/optimize.py) compares up to four schedules. It screens issues and coverage before cost, time or normalized balanced ranking. Up to five Kiwi fares, five hotels and ten timed venues per city search. Nearby airport pairs are not exhaustively compared. Python enumeration replaces CP-SAT. No global optimum or full weighted inconvenience score. |
| Budget, food, contingency, fees and independent arithmetic | Partial | [Audit](../travel/budget.py) recomputes the ledger from evidence. The planning subtotal separately applies explicit reserves. Tax-inclusive hotel totals are preferred. No admission, car, meal, baggage or optional fee quote was verified for F1. |
| Chronology, time zones, airport buffers, opening hours, required activities, lodging and completeness | Demonstrated for F1, limited generally | [Independent audit](../tests/audit_m2.py) checks raw weekly hours, actual airport pairs and drives, timestamps, stay dates and prices. [Schedule checks](../travel/schedule.py) cover connection and check-in rules. Arbitrary mandatory venue matching and airline-specific minimum connections are unverified. |
| Hard constraints, repairs and explanation | Partial | General scheduling asks for up to three revisions. Assembly compares at most three replacements after an initial proposal. No issue-free candidate is guaranteed. C1 shows a bounded cost conflict. Model repair under multiple successive failures remains unverified. |
| Risks, limits, retained turns and credential safety | Partial | [Design](../DESIGN.md) describes timeouts, capped tools, per-completion tokens, expiry, safe errors and read-only dispatch. Quotas interrupted retries. Limits do not enforce a monetary cap. |
| Runnable repository, sample requests, tests, logs and documented changes | Present | [Reviewer setup](../README.md), [cases](../tests/evaluate_m2.py), [evidence index](../evidence/README.md) and [offline tests](../tests/test_m2.py). Earlier simulation and model-double records are excluded below. |

## Inspect the domestic result

In [F1](../evidence/evaluation/F1.json), times are local. Seattle center departure was 05:03, reaching SEA at 05:45. AS590 departed at 07:15 and arrived at SFO at 09:32. A 10:32 drive reached the property at 11:13. Check-in was scheduled for 15:00. Confirm storage during the wait. The de Young Museum and Legion of Honor visits were 09:30–11:00 on March 3 and 4 respectively, inside their published 09:30–17:15 windows. Both days have routed drives there and back. Checkout was scheduled for 03:38 March 5, preceding a 03:53 drive to SFO. AS471 flew 06:05–08:19. The final drive ran 09:19–10:02. Confirm early checkout and pickup availability.

The selected ticket E10 costs USD 214 once across both slices. Casa Loma Hotel E24 quotes USD 251 after taxes and fees for three nights. USD 465 is the priced subtotal. The example request reserves USD 260 for four food days, USD 440 for eight rides, USD 80 for two visits and USD 150 for contingency. The planning subtotal is USD 1,395. Actual costs for the reserved items remain unavailable. Unknown costs never enter as free items.

[Lisbon and Madrid](../evidence/review-lisbon-madrid.json) each have three visits inside published weekly windows. The March 12 LIS–MAD flight runs 07:10–09:30 local, with an airport drive on each side. Operator research also appears under search_web. Three one-way tickets cost USD 53, 39 and 48. Lodging is USD 239 and 216. USD 595 plus USD 1,835 in requested reserves gives USD 2,430. There is no through fare or rail ticket. The audit found 18 routed drives and six hotel nights. The March 15 return day has airport journeys and no museum visit.

## Evaluation against section 5

The eight prospective trips were chosen before checking their full schedules. Independent feasibility of all eight was never established. Counts use the first recorded batch entry per case, including failures. F1 and C1 reuse the successful example captures. Earlier development attempts are linked in the evidence index. New retries do not overwrite or improve the original scores.

| Case and raw result | 2027 dates | Priced USD | Including reserves | Finding |
| --- | --- | ---: | ---: | --- |
| [F1 SEA–SFO](../evidence/evaluation/F1.json) | Mar 2–5 | 465 | 1,395 | Audited, no issues |
| [F2 SFO–LAS](../evidence/evaluation/F2.json) | Mar 2–5 | 247 | 1,177 | Audited, confirm late check-in |
| [F3 LAX–SFO](../evidence/evaluation/F3.json) | Apr 6–9 | 334 | 1,264 | Independent checks passed. Planner falsely flagged “both flights” |
| [F4 SEA–LAS](../evidence/evaluation/F4.json) | Mar 16–19 | 389 | 1,019 | Venue-hours search failed. No visits |
| [F5 SFO–SEA](../evidence/evaluation/F5.json) | Apr 13–15 | 516 | 1,231 | Audited, no issues |
| [F6 SAN–LAS](../evidence/evaluation/F6.json) | Apr 20–23 | 283 | 1,213 | Audited, no issues |
| [F7 BOS–DCA](../evidence/evaluation/F7.json) | May 4–8 | 1,101 | 2,396 | Reserves exceeded USD 2,000. Two additional false requirement warnings |
| [F8 LAS–SFO](../evidence/evaluation/F8.json) | Apr 27–30 | 552 | 1,182 | Venue-hours search failed. No visits |
| [C1 SEA–SFO](../evidence/evaluation/C1.json) | Mar 2–5 | 464 | 1,544 | USD 25 ceiling rejected |
| [C2 SFO–LAS](../evidence/evaluation/C2.json) | Mar 2–5 | 248 | 1,178 | Missed USD 10 ceiling |
| [C3 SFO–SEA](../evidence/evaluation/C3.json) | Apr 13–15 | — | — | No report for USD 50 request. Initial capture only retained RuntimeError |
| [C4 BOS–DCA](../evidence/evaluation/C4.json) | May 4–8 | 908 | 2,203 | USD 75 ceiling rejected |

- **Planning success, target ≥7/8.** Missed. Four of eight passed the independent checks with no planner issues. Even those four have unresolved prices. F3 passed the separate schedule audit. No claim of seven fully feasible trips.
- **Constraint compliance and completeness.** The four counted cases include both airport directions, two flights, all nights, driven transfers and visits. No plan carries an unconditional feasibility label. Universal compliance is unverified.
- **Error detection and correction, targets 16/16 and ≥14/16 within three revisions.** The 16 parameterized [fault trials](../tests/test_m2.py) each detected one distinct mutation of F1 and selected a different valid recorded alternative in one replacement. This is an offline optimizer result with a valid replacement supplied in the candidate set. Live model repair and generalization across scenarios remain unverified.
- **Conflicts, target 4/4.** Missed. Two of four were explained. These are all low-ceiling trials, with no claim of worldwide infeasibility. F3, F7 and C2 have corrected constraint handling verified against frozen records. Venue discovery now has a retry. [Hosted retries](../evidence/evaluation-retry/) did not establish new passes. F3 stopped after flight research and the others returned no report.
- **Traceability.** The independent audit checks source links, pickup timing, flight response prices, hotel totals, hours, visit locations, reserves and the displayed subtotal. Source completeness across unsupported journeys remains unverified.
- **Efficiency.** Median 25.90 seconds across all 12 chat submissions, including failures, below the 120-second target. The separate international run took 23.45 seconds. These are local elapsed times excluding server startup. Successful model responses carry token counts. Failed token usage and dollar charges were unavailable, so the USD 2 target is unverified.
- **Standalone comparison.** The [saved F1 response](../evidence/evaluation/standalone.json) ended at its token cap. It left airfare open, proposed overlapping Seattle and San Francisco stays and supplied no verifiable return schedule, hours or routed transfers. Its prices are unsupported. The agent supplied those schedule elements and priced inventory, but actual all-in cost and a comparable travel-time difference cannot be established. Groq returned HTTP 429 for daily tokens, blocking the rest of the comparison. One truncated response is insufficient to test the M1 hypothesis.

The first two-key provider suite passed 11/11. A later run passed ten checks and failed the native Groq flight loop with HTTP 429. A focused retry confirmed the daily token limit. After replenishment use the reviewer commands with a fresh directory. A new evaluation should keep failures and fixes separate.

