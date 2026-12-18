**Thread owner**:
The tenant a thread belongs to: the tenant of the caller who created it, or first started a run on it. Set once. Every row a run on the thread writes carries that tenant, and any other tenant gets a 404 for the thread.
_Avoid_: thread user (the owner is a tenant; any user in it may use the thread)
