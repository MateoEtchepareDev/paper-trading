import { afterEach, describe, expect, it, vi } from "vitest";

import { describeError } from "../src/api/errors";
import { apiGet, ApiError } from "../src/api/client";
import { i18n } from "../src/i18n";


function stubFetch(response: () => Response | Promise<Response>): void {
  vi.stubGlobal("fetch", vi.fn(response));
}

describe("API client", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("returns the JSON body of a successful call", async () => {
    stubFetch(() => Response.json({ admin: true }));
    const settings = await apiGet("/api/settings");
    expect(settings.admin).toBe(true);
  });

  it("turns the error envelope into an ApiError with its code, hint and details", async () => {
    stubFetch(
      () =>
        new Response(
          JSON.stringify({
            error: {
              code: "admin_required",
              message: "This needs the admin token.",
              hint: "open the link",
              details: { route: "x" },
            },
          }),
          { status: 401, headers: { "content-type": "application/json" } },
        ),
    );
    const error = await apiGet("/api/settings").catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 401, code: "admin_required", hint: "open the link" });
    expect(describeError(error, i18n.t).message).toBe("This needs the admin token.");
  });

  it("an unreachable server is a network error with translated text", async () => {
    stubFetch(() => Promise.reject(new TypeError("fetch failed")));
    const error = await apiGet("/api/settings").catch((caught: unknown) => caught);
    expect(error).toMatchObject({ code: "network" });
    await i18n.changeLanguage("es");
    expect(describeError(error, i18n.t).message).toBe(
      "No se puede contactar con el servidor.",
    );
  });

  it("an unknown code falls back to the generic text", () => {
    const error = new ApiError(500, {
      code: "something_new",
      message: "x",
      hint: null,
      details: {},
    });
    expect(describeError(error, i18n.t).message).toBe("Something went wrong.");
  });
});
