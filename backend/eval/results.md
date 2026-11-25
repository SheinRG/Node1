# Evaluation results

6 of 6 cases ended as they should. Run on 2026-11-25 21:25 UTC with qwen/qwen3.8-27b, openai/gpt-oss-20b and prompt version 2026-11-26.11.

Goals are synthetic. Repositories are real. Each number comes from the trace of a single run, so it will differ from run to run.

| Case | Fault | Ended as | Pass | Plan valid first try | Steps | Failed | Retries | Replans | Repairs | Fallbacks | Tool success | Findings | Grounded | Seconds | Tokens |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| normal |  | completed | yes | yes | 6 | 1 | 2 | 1 | 0 | 3 | 62% | 3 | 100% | 89 | 20073 |
| missing-repo |  | unable | yes | yes | 1 | 1 | 0 | 1 | 0 | 2 | 0% | 0 | n/a | 7 | 5323 |
| no-url |  | needs_clarification | yes | n/a | 0 | 0 | 0 | 0 | 0 | 0 | n/a | 0 | n/a | 1 | 329 |
| no-python |  | completed | yes | yes | 1 | 0 | 0 | 1 | 0 | 0 | 100% | 0 | n/a | 54 | 7449 |
| tool-timeout | tool_timeout | completed | yes | yes | 5 | 0 | 1 | 1 | 0 | 2 | 83% | 1 | 100% | 39 | 15958 |
| malformed-json | malformed_llm_json | completed | yes | no | 2 | 0 | 0 | 0 | 1 | 1 | 100% | 1 | 100% | 38 | 9257 |

## Cases

- **normal:** "Audit https://github.com/kennethreitz/records for security issues and suggest fixes." The normal path on a small repository. (run `20261125-211509-93b9`)
- **missing-repo:** "Audit https://github.com/pallets/quicksilver for security issues." The repository does not exist. The agent should say so and stop. (run `20261125-211753-d74b`)
- **no-url:** "Audit my project for bugs." No repository is named. The agent should ask and not guess. (run `20261125-211915-b044`)
- **no-python:** "Audit https://github.com/jquery/sizzle for code quality issues." The repository has no Python. The agent should report that and make no findings. (run `20261125-212031-cf1f`)
- **tool-timeout:** "Audit https://github.com/pallets/itsdangerous for security issues and suggest fixes." The first static analysis call hangs. (run `20261125-212240-b849`)
- **malformed-json:** "Check whether the dependencies of https://github.com/kennethreitz/records are outdated or unpinned." The first plan is cut in half. (run `20261125-212434-552b`)
