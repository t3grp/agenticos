/**
 * File types offered by the chat message composers.
 *
 * The plain-text tail is upstream 1.120.0's `TEXT_SUFFIXES` (code, logs and
 * other plain text the server reads as text, #3986): the upstream picker
 * carried it inline, the fork keeps the list here so both composers share it.
 *
 * Archives included (#2479): an agent with a workspace unpacks one into it, and one
 * without says it cannot - the composer does not know which agent will answer.
 */
export const CHAT_FILE_ACCEPT =
  "image/jpeg,image/png,image/gif,image/webp,image/tiff,.tiff,.tif,.txt,.md,.csv,.json,.py,.js,.ts,.tsx,.html,.css,.yaml,.yml,.toml,.xml,.sql,.sh,.pdf,.docx,.doc,.xlsx,.xlsm,.xls,.pptx,.odt,.ods,.odp,.msg,application/msword,application/vnd.ms-excel,application/vnd.openxmlformats-officedocument.presentationml.presentation,application/vnd.ms-outlook,application/vnd.oasis.opendocument.text,application/vnd.oasis.opendocument.spreadsheet,application/vnd.oasis.opendocument.presentation,application/xml,.zip,.tar.gz,.tgz,application/zip,application/x-zip-compressed,application/gzip,application/x-gzip,.adoc,.bash,.bat,.bib,.c,.cc,.cfg,.cjs,.conf,.cpp,.cs,.cxx,.dart,.diff,.fish,.go,.gql,.gradle,.graphql,.h,.hcl,.hh,.hpp,.ini,.java,.jsonl,.jsx,.kt,.kts,.lock,.log,.lua,.m,.markdown,.mjs,.mm,.ndjson,.patch,.php,.pl,.properties,.proto,.ps1,.r,.rb,.rs,.rst,.scala,.srt,.svelte,.swift,.tex,.tf,.tsv,.vtt,.vue,.zsh";
