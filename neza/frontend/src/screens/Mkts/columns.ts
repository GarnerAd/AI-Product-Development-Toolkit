/**
 * Shared column template for every quote list on the MKTS screen.
 *
 * `auto` columns size to each row's content, so numbers drift out of line
 * between rows. Fixed widths plus right alignment keep LEVEL and CHG stacked,
 * and using the same template in the header and the body keeps them aligned
 * even when a scrollbar appears.
 */
export const QUOTE_GRID = 'grid grid-cols-[minmax(0,1fr)_6.5rem_4.75rem] items-center gap-x-3 px-3'
