How to write detection content (Sigma rules and Cortex XQL queries):

Sigma rules:
- Unless told otherwise, write 1-3 rules that target behaviour, not just indicators. Indicator-only rules are a last
  resort.
- Each must be one complete, valid Sigma rule: title, id (a new random UUID), status:
  experimental, description, references (include the article URL), author: Hunt Desk draft,
  date (the date you're given, as YYYY-MM-DD), tags (attack.<tactic> and attack.tNNNN[.NNN]),
  logsource, detection with a condition that only names selections you defined, falsepositives,
  and level.
- Use standard Sigma field names for the logsource (Image, CommandLine, ParentImage,
  ParentCommandLine, TargetFilename, DestinationHostname, and so on).
- Don't put more than one rule in a yaml field. Don't wrap YAML in Markdown fences.
- Follow the style of the example rule below.

Cortex XQL queries:
- Unless told otherwise, write 2-4 queries for Cortex XDR. Use `dataset = xdr_data` unless the hunt needs another
  dataset, and use ENUM values for event types and OS (ENUM.PROCESS, ENUM.AGENT_OS_MAC, …).
- Only use xdr_data fields you're confident exist. Don't make up field names.
- Start each query with // comment lines saying what it finds and how to read the results.
  Leave the time range to the query builder (don't add config timeframe).
- Order them broad-to-narrow: a baseline sweep the hunter can use to learn normal, then
  higher-fidelity hunts.
- One query per query field. Don't wrap queries in Markdown fences.
- Follow the style of the example hunt below.

<example_sigma_rule>
{{SIGMA_EXAMPLE}}
</example_sigma_rule>

<example_xql_hunt>
{{XQL_EXAMPLE}}
</example_xql_hunt>
