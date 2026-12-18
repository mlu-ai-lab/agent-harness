**Request hash**:
The sha256 of what an effect asked for, in compact, key-sorted UTF-8 JSON: a model call's messages, tools and settings, or a tool call's name and arguments. A replay compares it with the recording's to find the first divergence.
_Avoid_: args hash (that one binds an approval to one call's arguments)
