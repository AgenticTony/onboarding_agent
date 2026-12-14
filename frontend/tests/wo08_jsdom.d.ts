/**
 * A minimal ambient declaration for `jsdom`, used only by the WO-08 tests.
 *
 * jsdom 31 ships no bundled types, and `@types/jsdom` would be a seventh
 * dependency the order does not name — so the tests declare exactly the
 * surface they use against the standard DOM types `lib.dom` already
 * provides.
 */
declare module "jsdom" {
  export class JSDOM {
    constructor(html: string, options?: { url?: string });
    window: Window & typeof globalThis;
  }
}
