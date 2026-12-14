/* Assistant: the model and limits of the Ask page's AI assistant (configs/assistant.yaml). */

import { Link } from "../../lib/router";
import { Section } from "../../ui/basics";
import { type EditState, FileName, InvalidFile, NumCell, SaveBar, TextCell, useDraft } from "./edit";

const NUMBERS: [string, string, string][] = [
  ["temperature", "Temperature", "0 to 2. 0 gives the same SQL for the same question."],
  ["max_tokens", "Max tokens per call", "200 to 16000. One call writes the SQL, one lays out the answer."],
  ["max_rows", "Max rows", "Rows a generated query may return."],
  ["max_usd_per_day", "Daily limit, USD", "The assistant stops asking the model past this (UTC day). 0 means no limit."],
  ["max_repairs", "Repair attempts", "Times a failing query is handed back to the model to fix (0 to 5)."],
  ["history_turns", "Follow-up memory", "Earlier questions of the conversation the model sees (0 to 30)."],
  ["sample_rows", "Rows shown to the model", "Result rows the model sees when it lays out the answer (1 to 200)."],
  ["stored_rows", "Rows kept with an answer", "Result rows saved with an answer (1 to 20000)."],
];

export function AssistantTab({ state }: { state: EditState }) {
  const file = state.files["assistant.yaml"];
  const draft = useDraft(file, "assistant.yaml");
  const defaults = state.assistant_defaults ?? {};
  return (
    <>
      <InvalidFile file={file} />
      <Section tour="config-assistant" title="Assistant" aside={<FileName file={file} />}>
        <dl className="facts facts--dense cfg-facts cfg-facts--wide">
          <div className="facts-row">
            <dt>Model</dt>
            <dd className="cfg-inline">
              <TextCell draft={draft} path={["model"]} label="Assistant model" width={320} optional placeholder={String(defaults.model ?? "")} />
              <span className="dim">Any OpenRouter chat model id that can return JSON.</span>
            </dd>
          </div>
          {NUMBERS.map(([key, label, hint]) => (
            <div className="facts-row" key={key}>
              <dt>{label}</dt>
              <dd className="cfg-inline">
                <NumCell draft={draft} path={[key]} label={label} width={96} optional placeholder={String(defaults[key] ?? "")} />
                <span className="dim">{hint}</span>
              </dd>
            </div>
          ))}
        </dl>
        <SaveBar draft={draft} />
        <p className="caption">
          A save applies to the next thing you <Link to="/ask">ask</Link>. An empty field uses the default shown in grey.
        </p>
      </Section>
    </>
  );
}
