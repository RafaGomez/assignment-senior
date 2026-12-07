# AI use

**Important**: Having only two hours was a key factor when deciding how to work.

- I used openspec to quickly kick off the project, transforming the assessment into specifications that I later reviewed. I focused on a simple solution, specifying the use of SQLite to orient it toward lightweight local testing to validate the flow.
- I asked another model (Gemini Neon) for a second opinion, and it caught several issues regarding working with transactions and SQLite, as well as avoiding an infinite loop. Using models from different providers improves validation.
- I asked it to generate an explanation of the solution in a presentation format so I could review it more quickly (it's saved in this project as HTML).
- **What did I review?** - The end-to-end (e2e) test scenarios, noticing there was only one and requesting a few more that I considered important. When creating these scenarios, the agent detected a bug.
- The DESIGN.md file was created and updated with AI, with me giving it a final review and tweaking a few things.