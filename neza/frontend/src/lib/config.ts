/** Product identity, rendered from a single source so the brand name can change
 *  in exactly one place. */
export const APP_NAME = 'Neza'
export const APP_VERSION = '0.1.0'

/** Top-bar tab order. Adding a screen here auto-wires the switcher. */
export const TABS = ['MKTS', 'BTST', 'PORT', 'NODE', 'AGENTS', 'NEWS', 'RSCH', 'ECON', 'SOV'] as const
export type TabId = (typeof TABS)[number]