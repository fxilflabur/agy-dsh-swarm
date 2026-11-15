declare module "main" {
  export function swarm(): I32;
  export function post_message(): I32;
  export function read_board(): I32;
  export function swarm_wait(): I32;
  export function polytoken_hook_session_start(): I32;
  export function polytoken_hook_pre_user_prompt(): I32;
}
declare module "extism:host" {
  interface user {
    polytoken_plugin_shell_exec(ptr: I64): I64;
    polytoken_plugin_emit_card(ptr: I64): I64;
    polytoken_plugin_session_state(ptr: I64): I64;
  }
}
// Host-provided config globals. `Config` is set by the Extism runtime from the
// plugin's config_schema values; it is not declared by @extism/js-pdk types, so
// it is declared here. readConfigValue() in index.ts guards every access with
// try/catch because the global's presence on older hosts is unverified.
declare const Config: { get(key: string): string | null };
