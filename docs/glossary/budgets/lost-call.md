**Lost call**:
A model call a kill cut off before its step's result was saved. The provider may have billed it, and the step runs again on resume.
_Avoid_: retry (the kernel never retries a model call; the step re-runs)
