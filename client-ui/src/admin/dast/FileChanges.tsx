import { DiffEditor, Editor, loader } from "@monaco-editor/react";
import { Flex, Menu, Tag } from "antd";
import * as monaco from "monaco-editor/esm/vs/editor/edcore.main";
import "monaco-editor/esm/vs/basic-languages/monaco.contribution";
import EditorWorker from "monaco-editor/esm/vs/editor/editor.worker?worker&inline";
import { useState } from "react";
import { languageForFile } from "../../lib/monacoLanguage";

// The page carries its own editor: an approval never depends on a public CDN.
window.MonacoEnvironment = { getWorker: () => new EditorWorker() };
loader.config({ monaco });

export type FileChange = {
  target: string;
  name: string;
  change: "added" | "changed" | "removed" | "unchanged";
  before: string | null;
  after: string | null;
};

const COLORS: Record<string, string | undefined> = { added: "green", changed: "gold", removed: "red" };
const OPTIONS = {
  readOnly: true, domReadOnly: true, minimap: { enabled: false }, wordWrap: "on", scrollBeyondLastLine: false,
  automaticLayout: true, fontSize: 12,
} as const;

/** The library disposes a diff's models before its editor, which Monaco reports as an error; the editor frees them itself. */
function freeModels(editor: monaco.editor.IStandaloneDiffEditor): void {
  const models = editor.getModel();
  editor.onDidDispose(() => {
    models?.original.dispose();
    models?.modified.dispose();
  });
}

/** The proposed files; a replaced one is compared with what the target holds now. */
export function FileChanges({ files }: { files: FileChange[] }) {
  const [selected, setSelected] = useState("");
  const several = new Set(files.map((file) => file.target)).size > 1;
  const key = (file: FileChange) => `${file.target}/${file.name}`;
  const file = files.find((item) => key(item) === selected) ?? files.find((item) => item.change !== "unchanged") ?? files[0];
  if (!file) return null;
  const language = languageForFile(monaco.languages.getLanguages(), file.name) ?? "plaintext";
  return (
    <Flex className="dast-files" gap={12}>
      <Menu
        selectedKeys={[key(file)]}
        onSelect={(event) => setSelected(event.key)}
        items={files.map((item) => ({
          key: key(item),
          title: key(item),
          label: <Flex justify="space-between" align="center" gap={8}>
            <span className="dast-file-name">{several ? key(item) : item.name}</span>
            <Tag bordered={false} color={COLORS[item.change]}>{item.change}</Tag>
          </Flex>,
        }))}
      />
      <div className="dast-file">
        {file.change === "changed"
          ? <DiffEditor language={language} original={file.before ?? ""} modified={file.after ?? ""}
              keepCurrentOriginalModel keepCurrentModifiedModel onMount={freeModels}
              options={{ ...OPTIONS, hideUnchangedRegions: { enabled: true } }} />
          : <Editor language={language} value={file.after ?? file.before ?? ""} options={OPTIONS} />}
      </div>
    </Flex>
  );
}
