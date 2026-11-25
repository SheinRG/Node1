# Decisions

A short log of choices that are not obvious from the code. Newest phase last.

## Phase 1: tools

**Default models differ from the original plan.** The plan named `llama-3.3-70b-versatile` and
`llama-3.1-8b-instant`. Groq's deprecation page lists both with a shutdown date of 2026-08-16, so the
defaults are the replacements Groq names: `openai/gpt-oss-120b` and `openai/gpt-oss-20b`. Both are
environment variables.

**The audited repository is treated as hostile.** No repository code is executed. That takes more
than not calling it, because `python -m` puts the working directory on the import path and analyzers
read configuration from what they scan. Analyzers therefore run with `python -P` from an empty
directory, and repository-owned configuration files are ignored. A test plants shadow modules and
hostile config files and runs the real analyzers against them. Removing each protection makes that
test fail, except that `-P` and the empty directory back each other up, so the import attack only
works when both are gone.

**Inline `noqa` and `nosec` are honoured.** They are a visible decision about one line. The cost is
that a repository can still hide individual lines this way.

**git does nothing except copy files.** Hooks, stored credentials, LFS filters and every protocol
other than HTTPS are turned off. Symlinks are checked out as plain text, so none can point outside
the clone. Only public repositories are supported, and the GitHub token is sent to
`api.github.com` and nowhere else.

**Tools raise one error type.** A tool may only let `ToolError` escape, and its `kind` tells the
agent what sort of fix makes sense. Unexpected exceptions are logged with a traceback and become
`upstream_error`, so a bug costs one step and not the whole run.

**Tool inputs reject unknown fields.** If the planner invents an argument, a validation error it can
repair is better than a call that silently does something else.

**Partial success is a result, total failure is an error.** If bandit times out but ruff and radon
finish, the agent gets their issues plus a record of what failed. The same goes for PyPI lookups.

**Some surprising results are not errors.** Zero Python files and zero manifests are valid outputs.
Deciding whether they are a problem is the verifier's job, which keeps that judgement with the LLM.

**The summary takes turns between analyzers.** The LLM only sees a short sample of issues. Sorting by
severity alone let many medium lint issues push out every low-severity security issue.

**Test code is left out by default.** In `psf/requests`, 737 of 896 issues are in tests, mostly
bandit flagging `assert`. The agent can pass `include_tests`, and the summary always states how many
issues were left out.

**Large repositories can be audited in part.** A repository over the size limit is refused before
cloning. With a `path`, a sparse and blobless clone downloads only that directory. The size GitHub
reports includes history, so it overstates what a shallow clone needs, which makes the limit
conservative.

**A rate limit does not block analysis.** If GitHub refuses the size check because of a rate limit,
the tool says it skipped the check and clones anyway. The clone timeout still bounds the cost.

**Severity from a tool is not severity in the report.** Ruff has no severity levels, so rule families
are mapped onto high, medium and low only to sort the sample. Impact on the project is judged by the
reporter.

**File reads use the raw content host.** It does not count against the 60 API calls per hour that
are available without a token. Metadata and listings are cached for one run. Failures are never
cached, so a retry is a real retry.

**Extra modules beyond the planned layout.** `github_client`, `workspace`, `process`, `analyzers`,
`manifests` and `repo_ref` exist so that each tool file stays about the tool. `session` builds the
tools for one run and cleans up after it.
