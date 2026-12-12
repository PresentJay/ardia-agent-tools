# Use cases

The useful unit isn't a new browser command; it's a browser task with an ID and a cleanup step. The examples below are deliberately read-only and use no real accounts.

- **Docs preview:** An agent is already editing release notes in a worktree. Ask it to verify a particular title on your local preview, not browse your currently open tab. The script reads only `h1` and checks the expected text.
- **Side-by-side release check:** Compare an old rendering and a preview URL while you continue browsing. Use independent task IDs so a job never depends on the other job's selected tab. The demo compares known fixture headings; it does not benchmark or diff whole websites.
- **Handoff after an interruption:** Keep the task ID in the same work context. A later process can read a status field and close the tab, provided the session still exists. This does not make the session permanent or isolate account data.

### What influenced the design

- [Ardia's official CLI](https://ardia.dev/cli/) already provides background tabs, DevTools, and scripts. Use it for richer interactions; this project adds an opinionated task lifecycle and read-only entry points.
- [ego(lite) Spaces](https://www.egolite.app/document/en/docs/space) illustrate reusing a task ID and keeping parallel results separate. Task IDs here are CLI sessions, not visual Spaces.
- [Aside's developer guide](https://docs.aside.com/help/developers) distinguishes direct browser scripting from handing a job to a built-in agent. Ardia Task stays on the direct-control side.

Run `python3 examples/workflow_proof.py --repeats 1` with a running Ardia and its CLI to exercise a same-URL missing marker and selective retry against synthetic localhost pages.
