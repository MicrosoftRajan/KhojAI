import { z } from 'zod';

// docs/extraction-contract.md. Data of another shape is not shown; the text always is.
export const Table = z.object({
  caption: z.string().nullish(),
  columns: z.array(z.string()),
  rows: z.array(z.array(z.string())),
});
export type Table = z.infer<typeof Table>;

export const Chart = z.object({
  caption: z.string().nullish(),
  description: z.string().nullish(),
  series: z.array(
    z.object({ name: z.string(), points: z.array(z.tuple([z.string(), z.string().nullable()])) }),
  ),
});
export type Chart = z.infer<typeof Chart>;
