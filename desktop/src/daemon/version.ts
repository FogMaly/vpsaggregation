declare const __FOGNAS_DAEMON_BUILD_HASH__: string | undefined;
declare const __FOGNAS_BUNDLED_CJS__: boolean | undefined;

export const DAEMON_VERSION = "0.1.0";
export const DAEMON_BUILD_HASH: string =
  typeof __FOGNAS_DAEMON_BUILD_HASH__ === "string" && __FOGNAS_DAEMON_BUILD_HASH__.length > 0
    ? __FOGNAS_DAEMON_BUILD_HASH__
    : "dev";

export function isPackagedRuntime(): boolean {
  return typeof __FOGNAS_BUNDLED_CJS__ === "boolean" && __FOGNAS_BUNDLED_CJS__;
}
