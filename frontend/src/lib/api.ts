import { z } from "zod";

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

export const dietSchema = z.enum([
  "veg",
  "jain",
  "eggetarian",
  "nonveg",
]);

export const profileInputSchema = z.object({
  diet: dietSchema,
  allergens: z.array(z.string()),
  city: z.string().min(1),
  budget: z.number().int().positive().max(21474836),
  address_line: z.string().min(1).max(500),
  latitude: z.number().min(-90).max(90),
  longitude: z.number().min(-180).max(180),
});

export const profileSchema = profileInputSchema.extend({
  version: z.number().int(),
});

export const userSchema = z.object({
  user_id: z.string().uuid(),
  email: z.string().nullable(),
  profile: profileSchema,
});

export const optionsSchema = z.object({
  cities: z.array(
    z.object({
      name: z.string(),
      latitude: z.number(),
      longitude: z.number(),
    }),
  ),
  allergens: z.array(z.string()),
});

export type ProfileInput = z.infer<typeof profileInputSchema>;
export type Profile = z.infer<typeof profileSchema>;
export type User = z.infer<typeof userSchema>;
export type CatalogueOptions = z.infer<typeof optionsSchema>;

type RequestOptions = {
  method?: string;
  body?: unknown;
  signal?: AbortSignal;
};

export function errorFromResponse(status: number, data: unknown): ApiError {
  const structured = z.object({
    detail: z.object({
      code: z.string(),
      message: z.string(),
    }),
  }).safeParse(data);

  if (structured.success) {
    return new ApiError(
      status,
      structured.data.detail.code,
      structured.data.detail.message,
    );
  }

  const validation = z.object({
    detail: z.array(
      z.object({
        loc: z.array(z.union([z.string(), z.number()])),
        msg: z.string(),
      }),
    ),
  }).safeParse(data);

  if (validation.success) {
    return new ApiError(
      status,
      "VALIDATION_ERROR",
      validation.data.detail.map(
        (item) => `${item.loc.slice(1).join(".")}: ${item.msg}`,
      ).join("; "),
    );
  }

  return new ApiError(
    status,
    "REQUEST_FAILED",
    "The request could not be completed. Please try again.",
  );
}

export async function apiRequest<T>(
  path: string,
  schema: z.ZodType<T>,
  options: RequestOptions = {},
): Promise<T> {
  const response = await fetch(path, {
    method: options.method ?? "GET",
    credentials: "same-origin",
    cache: "no-store",
    signal: options.signal,
    headers:
      options.body !== undefined
        ? { "Content-Type": "application/json" }
        : undefined,
    body:
      options.body !== undefined
        ? JSON.stringify(options.body)
        : undefined,
  });

  const data: unknown = await response.json().catch(() => null);

  if (!response.ok) {
    throw errorFromResponse(response.status, data);
  }

  const parsed = schema.safeParse(data);

  if (!parsed.success) {
    throw new ApiError(
      502,
      "INVALID_SERVER_RESPONSE",
      "An unexpected server response was received.",
    );
  }

  return parsed.data;
}

export const accountApi = {
  me(signal?: AbortSignal) {
    return apiRequest("/api/session", userSchema, { signal });
  },

  options(signal?: AbortSignal) {
    return apiRequest("/api/session/options", optionsSchema, {
      signal,
    });
  },

  login(email: string, password: string) {
    return apiRequest(
      "/api/session",
      z.object({ authenticated: z.literal(true) }),
      {
        method: "POST",
        body: { email, password },
      },
    );
  },

  signup(email: string, password: string, profile: ProfileInput) {
    return apiRequest(
      "/api/session/signup",
      z.object({ authenticated: z.literal(true) }),
      {
        method: "POST",
        body: {
          email,
          password,
          profile: profileInputSchema.parse(profile),
        },
      },
    );
  },

  updateProfile(profile: ProfileInput) {
    return apiRequest(
      "/api/commerce/auth/profile",
      profileSchema,
      {
        method: "PUT",
        body: profileInputSchema.parse(profile),
      },
    );
  },

  logout() {
    return apiRequest(
      "/api/session",
      z.object({ authenticated: z.literal(false) }),
      { method: "DELETE" },
    );
  },
};

export function readableError(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message;
  }

  if (error instanceof z.ZodError) {
    return "Please check the required information.";
  }

  return "Unable to connect to Twiggy Genie. Please try again.";
}
