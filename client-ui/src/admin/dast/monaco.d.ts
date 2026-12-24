declare module "monaco-editor/esm/vs/editor/edcore.main" {
  export * from "monaco-editor";
}
declare module "monaco-editor/esm/vs/editor/editor.worker?worker&inline" {
  const EditorWorker: new () => Worker;
  export default EditorWorker;
}
