declare module "*.wasm" {
  const mod: WebAssembly.Module;
  export default mod;
}
declare module "*.txt" {
  const text: string;
  export default text;
}
