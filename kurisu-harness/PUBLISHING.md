# Publishing standard — GitHub-ready

The binding standard for anything pushed from this lab to GitHub, this
repo or any other. It binds every publisher — the lab's agents and Muse
alike. Kurisu's AGENTS.md 6.2b carries the binding summary; this file is
the full text. Set by madchaz, 2026-12-02.

## The rule

Nothing is pushed unless it is GitHub ready, all three legs:

1. **No lab-specific information, and no security information at all**
   (below).
2. **Changelog**: an entry covering the change, in the same push.
3. **Install instructions current**: the documentation matches what the
   tree needs, and the install procedure has the installing agent
   validate every required site value with its user before use.

## Security information — never published, in any form

- Secret values — passwords, tokens, API keys, private keys, session
  credentials — never appear, in any encoding (plain, base64, hex, split
  across lines, or inside a screenshot or transcript), in any file: code,
  config, manifest, doc, changelog, test, or example.
- Kubernetes Secrets are published as **inventory only**: name,
  namespace, type, key names — never a manifest carrying `data` or
  `stringData` values. The secrets table in `INSTALL.md` is the model.
- The only allowed shapes for a credential in the tree are references:
  an environment variable name, an `{env:…}` placeholder, `CHANGE_ME`, a
  Secret name + key reference, or the path of a private file that is
  itself never committed.
- A secret value found in the tree stops the push. Treat it as exposed:
  report it to the user, and rotate it if it is live.

## Lab-specific information — placeholders only

Site values — the mail domain, service addresses, node hostnames,
account names and home paths, network topology — live only in live
files. Published copies carry the placeholders inventoried in
`INSTALL.md` (Site configuration); the publish pipeline substitutes them
mechanically (see Enforcement). Never edit a published copy to carry a
real value, and never bypass the pipeline. Project identity — the
harness's and agents' names, the repo's own name — is not site
configuration and stays.

## Enforcement — mechanical, not vigilance

- `toolbox-assemble.sh` ends with (a) the placeholder substitution pass
  and (b) a security scan of the whole tree: credential-shaped
  assignments carrying literal values, private-key blocks, bearer
  tokens, Secret manifests with data, and any surviving lab value. A
  scan hit fails the run, and the push does not happen until it is
  resolved.
- Anything assembled by hand gets the same checks before it is pushed:
  run the scan patterns over the tree and read the diff.

## History

Earlier commits may contain lab-specific values from before this
standard. They contain no security information (verified 2026-12-02,
full-tree audit); the past is not rewritten. The standard governs the
current tree and every future push — madchaz's ruling, 2026-12-02:
"Can't fix the past, can only learn from it."
