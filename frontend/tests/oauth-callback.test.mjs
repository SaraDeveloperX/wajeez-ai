import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import * as oauth from "../src/lib/oauthCallback.ts";
import {
  createOAuthCallbackExchange,
  finishOAuthCallback,
  getOAuthCallbackDestination,
  getOAuthCallbackUrl,
} from "../src/lib/oauthCallback.ts";

test("Supabase browser client disables automatic URL exchange", async () => {
  const source = await readFile(
    new URL("../src/lib/supabase.ts", import.meta.url),
    "utf8",
  );

  assert.equal(source.includes("detectSessionInUrl: false"), true);
  assert.equal(source.includes("detectSessionInUrl: true"), false);
});

test("Strict Mode-style repeated completion exchanges a code once", async () => {
  let exchanges = 0;
  const complete = createOAuthCallbackExchange(async () => ({
    auth: {
      exchangeCodeForSession: async (code) => {
        exchanges += 1;
        assert.equal(code, "test-code");
        return { data: { session: {} }, error: null };
      },
    },
  }));

  const [first, second] = await Promise.all([
    complete("test-code"),
    complete("test-code"),
  ]);

  assert.equal(first, true);
  assert.equal(second, true);
  assert.equal(exchanges, 1);
});

test("successful exchange persists through the client and redirects home", async () => {
  let exchangeFinished = false;
  let cleaned = false;
  let destination = null;
  const complete = createOAuthCallbackExchange(async () => ({
    auth: {
      exchangeCodeForSession: async () => {
        exchangeFinished = true;
        return { data: { session: {} }, error: null };
      },
    },
  }));

  const succeeded = await finishOAuthCallback({
    code: "test-code",
    completeExchange: complete,
    cleanUrl: () => {
      assert.equal(exchangeFinished, true);
      cleaned = true;
    },
    navigate: (value) => {
      destination = value;
    },
  });

  assert.equal(succeeded, true);
  assert.equal(cleaned, true);
  assert.equal(destination, "/");
});

test("a later sign-in exchanges its own code instead of reusing an earlier success", async () => {
  const codes = [];
  const complete = createOAuthCallbackExchange(async () => ({
    auth: {
      exchangeCodeForSession: async (code) => {
        codes.push(code);
        return { data: { session: code === "first" ? {} : null }, error: null };
      },
    },
  }));
  assert.equal(await complete("first"), true);
  assert.equal(await complete("second"), false);
  assert.deepEqual(codes, ["first", "second"]);
});

test("provider errors in query or fragment prevent code exchange", () => {
  for (const suffix of [
    "?code=unused&error=access_denied",
    "?code=unused#error=access_denied",
    "?code=unused&error_description=Denied",
  ]) {
    const input = oauth.readOAuthCallback?.(new URL("https://current.example/auth/callback" + suffix));
    assert.equal(input?.code, null);
  }
  assert.deepEqual(
    oauth.readOAuthCallback?.(new URL("https://current.example/auth/callback?code=valid")),
    { code: "valid", cancelled: false },
  );
});

test("cancelled OAuth returns home with a cancellation notice and no exchange", async () => {
  const destinations = [];
  const succeeded = await finishOAuthCallback({
    code: null,
    cancelled: true,
    completeExchange: async () => { throw new Error("must not exchange"); },
    cleanUrl: () => destinations.push("clean"),
    navigate: (destination) => destinations.push(destination),
  });
  assert.equal(succeeded, false);
  assert.deepEqual(destinations, ["clean", "/?auth_error=cancelled"]);
});

test("missing callback code cleans the URL and fails safely", async () => {
  let loaded = false;
  let cleaned = false;
  let destination = null;
  const complete = createOAuthCallbackExchange(async () => {
    loaded = true;
    throw new Error("client should not load");
  });

  const succeeded = await finishOAuthCallback({
    code: null,
    completeExchange: complete,
    cleanUrl: () => {
      cleaned = true;
    },
    navigate: (value) => {
      destination = value;
    },
  });

  assert.equal(succeeded, false);
  assert.equal(loaded, false);
  assert.equal(cleaned, true);
  assert.equal(destination, "/?auth_error=1");
});

test("exchange failure cleans sensitive URL data before safe redirect", async () => {
  const order = [];
  const complete = createOAuthCallbackExchange(async () => ({
    auth: {
      exchangeCodeForSession: async () => ({
        data: { session: null },
        error: new Error("exchange failed"),
      }),
    },
  }));

  const succeeded = await finishOAuthCallback({
    code: "test-code",
    completeExchange: complete,
    cleanUrl: () => {
      order.push("clean");
    },
    navigate: (destination) => {
      order.push("navigate:" + destination);
    },
  });

  assert.equal(succeeded, false);
  assert.deepEqual(order, ["clean", "navigate:/?auth_error=1"]);
});

test("thrown exchange failure fails without logging", async () => {
  let logged = false;
  const originalError = console.error;
  console.error = () => {
    logged = true;
  };

  try {
    const complete = createOAuthCallbackExchange(async () => ({
      auth: {
        exchangeCodeForSession: async () => {
          throw new Error("exchange failed");
        },
      },
    }));

    assert.equal(await complete("test-code"), false);
    assert.equal(logged, false);
  } finally {
    console.error = originalError;
  }
});

test("callback exchange times out instead of leaving the callback pending", async () => {
  const complete = createOAuthCallbackExchange(
    async () => ({
      auth: {
        exchangeCodeForSession: async () => new Promise(() => {}),
      },
    }),
    5,
  );

  assert.equal(await complete("test-code"), false);
});

test("success and failure use safe callback destinations", () => {
  assert.equal(getOAuthCallbackDestination(true), "/");
  assert.equal(getOAuthCallbackDestination(false), "/?auth_error=1");
});

test("OAuth redirect targets the dedicated callback route", () => {
  assert.equal(
    getOAuthCallbackUrl("https://wajeez-staging-two.vercel.app"),
    "https://wajeez-staging-two.vercel.app/auth/callback",
  );
});

test("sign-in stays on the current deployment when the canonical site differs", () => {
  const previousSiteUrl = process.env.NEXT_PUBLIC_SITE_URL;
  process.env.NEXT_PUBLIC_SITE_URL = "https://older-wajeez.example";

  try {
    for (const origin of [
      "https://current-wajeez.example",
      "http://localhost:3000",
    ]) {
      assert.equal(getOAuthCallbackUrl(origin), `${origin}/auth/callback`);
      assert.equal(getOAuthCallbackUrl(`${origin}/`), `${origin}/auth/callback`);
    }
  } finally {
    if (previousSiteUrl === undefined) delete process.env.NEXT_PUBLIC_SITE_URL;
    else process.env.NEXT_PUBLIC_SITE_URL = previousSiteUrl;
  }
});
