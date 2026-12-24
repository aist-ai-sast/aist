import type { languages } from "monaco-editor";

/** The language Monaco registers for a file name, if any. */
export function languageForFile(registered: languages.ILanguageExtensionPoint[], path: string): string | undefined {
  const name = path.toLowerCase().split("/").pop() ?? "";
  const extension = name.includes(".") ? `.${name.split(".").pop()}` : "";
  return registered.find((language) =>
    (extension && language.extensions?.includes(extension)) || language.filenames?.includes(name))?.id;
}
