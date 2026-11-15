export declare function ok(data: unknown): { ok: true; data: unknown };
export declare function err(error: unknown): { ok: false; error: unknown };
export declare function shellExec(
  command: string,
  timeoutSeconds?: number | null,
): {
  ok: boolean;
  exit_code: number | null;
  stdout: string;
  stderr: string;
  error?: string;
};
export declare function emitCard(
  markdown: string,
  durable: boolean,
): { ok: boolean; error?: string };
export declare function inputJson<T = unknown>(): T;
export declare function outputJson(envelope: unknown): void;
export declare function allowHook(): { outcome: "allow" };
export declare function acceptHook(): { outcome: "accept" };
export declare function rejectHook(reason: string): { outcome: "reject"; reason: string };
