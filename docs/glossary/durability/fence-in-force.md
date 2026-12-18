**Fence in force**:
The fence the code running now writes under: `LangGraphHost` puts its execution's fence in force (`fenced`) for the whole of `start` or `resume`, and every store write, and the ledger read that decides a send, checks it. With none in force, as in PlainHost, nothing is checked.
