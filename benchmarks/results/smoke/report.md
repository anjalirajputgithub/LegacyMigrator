# Benchmark report

Started 2026-12-21T08:09:46.067068+00:00 UTC

Mode **smoke**. Recorded **35/35** case/strategy rows.
Groq model **unused**. Reserved requests **0**.

| Strategy | Cases | Behavioural correctness | Infrastructure failures |
| --- | ---: | ---: | ---: |
| smoke | 35 | Unavailable | 0 |

## Paired comparison with the complete pipeline

| Alternative | Common scored cases | D minus alternative |
| --- | ---: | ---: |
| A | 0 | Unavailable |
| B | 0 | Unavailable |
| C | 0 | Unavailable |
| D-no-static | 0 | Unavailable |
| D-no-rag | 0 | Unavailable |
| D-no-critique | 0 | Unavailable |
| D-no-repair | 0 | Unavailable |

## Cases requiring investigation

- **smoke / old-except** — Original source analyzed in target syntax mode.
  - legacy.py: Python syntax error at line 4: multiple exception types must be parenthesized
- **smoke / legacy-print** — Original source analyzed in target syntax mode.
  - legacy.py: Python syntax error at line 2: Missing parentheses in call to 'print'. Did you mean print(...)?
- **smoke / long-arithmetic** — Original source analyzed in target syntax mode.
  - legacy.py: Python syntax error at line 2: invalid decimal literal
- **smoke / raw-input** — Interactive stdin is outside supported characterization.
- **smoke / browser-dom** — DOM access requires a browser runtime.
