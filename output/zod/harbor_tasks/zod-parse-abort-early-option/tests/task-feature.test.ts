import { describe, expect, test } from "vitest";
import * as z from "zod/v4";

describe("abortEarly option", () => {
  test("object aborts early on first validation issue", () => {
    const schema = z.object({
      a: z.string(),
      b: z.string(),
      c: z.string(),
    });

    const result = schema.safeParse({ a: 123, b: 456, c: 789 }, { abortEarly: true });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues.length).toBe(1);
      expect(result.error.issues[0].path).toEqual(["a"]);
    }
  });

  test("array aborts early on first validation issue", () => {
    const schema = z.array(z.string());

    const result = schema.safeParse([123, 456, 789], { abortEarly: true });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues.length).toBe(1);
      expect(result.error.issues[0].path).toEqual([0]);
    }
  });

  test("object without abortEarly reports multiple issues", () => {
    const schema = z.object({
      a: z.string(),
      b: z.string(),
      c: z.string(),
    });

    const result = schema.safeParse({ a: 123, b: 456, c: 789 });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues.length).toBe(3);
    }
  });
});
