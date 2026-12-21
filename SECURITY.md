# Running CodeLens safely

CodeLens is a local, single-user study tool. Programs and agent-generated patches
execute with your operating system permissions. They can use the network and access
your files. Only use trusted inputs and projects. Do not expose the server on a public
host, a school network or a tunnel. A time limit and temporary folder do not isolate code.

The default launcher binds to 127.0.0.1. Browser origin and host checks reduce accidental
cross-site access. They do not authenticate local clients. Python's optional
`CODELENS_SANDBOX=strict` restricts imports and builtins only for Python.

The editor saves work in browser storage. Metrics and learned cards live in
`backend/data` by default. Keep these, your environment file, exports and logs private.
The default rule-based agent runs locally. Selecting a model provider or asking it to
identify an unknown data structure can send source, input and execution details to that
provider. Never use confidential examples.

**My API** sends a key through the loopback backend to the HTTPS provider you select.
Check the destination before entering your key. CodeLens does not save this key in browser
storage, environment files or metrics. Do not share network captures or provider credentials.
The update button contacts the public GitHub releases API only on request. Downloaded updates
are installed manually. Keep personal data and settings out of redistributed folders.

## Reporting a concern

Use GitHub's private **Report a vulnerability** option if available. Otherwise open
an issue asking the maintainer for a private channel without posting reproduction
details. Never attach real credentials, student work or sensitive logs.
