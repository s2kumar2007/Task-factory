import { describe, expect, test } from "vitest";
import * as z from "zod/v4";
import { compactError } from "zod/v4/core";

describe("compactError", () => {
  test("flattens simple object errors with dot-separated paths", () => {
    const schema = z.object({
      user: z.object({
        name: z.string(),
        age: z.number(),
      }),
    });
    const result = schema.safeParse({ user: { name: 123, age: "abc" } });
    expect(result.success).toBe(false);
    if (!result.success) {
      const compact = compactError(result.error);
      expect(Object.keys(compact)).toContain("user.name");
      expect(Object.keys(compact)).toContain("user.age");
    }
  });

  test("handles array indices in paths", () => {
    const schema = z.object({
      items: z.array(z.string()),
    });
    const result = schema.safeParse({ items: ["valid", 123] });
    expect(result.success).toBe(false);
    if (!result.success) {
      const compact = compactError(result.error);
      expect(compact["items[1]"]).toBeDefined();
    }
  });

  test("supports custom mapper function", () => {
    const schema = z.object({
      email: z.string(),
    });
    const result = schema.safeParse({ email: 123 });
    expect(result.success).toBe(false);
    if (!result.success) {
      const compact = compactError(result.error, (issue) => `Error: ${issue.code}`);
      expect(compact["email"]).toBe("Error: invalid_type");
    }
  });

  test("handles root / form-level errors", () => {
    const schema = z.string().min(5);
    const result = schema.safeParse("abc");
    expect(result.success).toBe(false);
    if (!result.success) {
      const compact = compactError(result.error);
      expect(compact[""]).toBeDefined();
    }
  });
});
