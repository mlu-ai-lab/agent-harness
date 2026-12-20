import { z } from "zod/v4";

// Set this before AG-UI constructs schemas that would probe for eval.
z.config({ jitless: true });
