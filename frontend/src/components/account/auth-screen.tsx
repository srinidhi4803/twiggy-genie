"use client";

import { useState, useSyncExternalStore, type FormEvent } from "react";

import { readInviteFragment, subscribeInviteFragment } from "@/lib/collaborative-groups";

import {
  accountApi,
  readableError,
  type User,
} from "@/lib/api";

import {
  emptyProfile,
  ProfileFields,
} from "./profile-fields";

export function AuthScreen({
  onAuthenticated,
}: {
  onAuthenticated: (user: User) => void;
}) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [profile, setProfile] = useState(emptyProfile);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  const signup = mode === "signup";
  const invitation = useSyncExternalStore(subscribeInviteFragment, readInviteFragment, () => null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (pending) return;

    setPending(true);
    setError("");

    try {
      if (signup) {
        await accountApi.signup(email, password, profile);
      } else {
        await accountApi.login(email, password);
      }

      setPassword("");

      const user = await accountApi.me();
      onAuthenticated(user);
    } catch (reason) {
      setError(readableError(reason));
    } finally {
      setPending(false);
    }
  }

  return (
    <main className="account-page">
      <div className="account-shell">
        <header className="brand">
          <span className="brand-mark" aria-hidden="true">T</span>
          <span>Twiggy Genie</span>
        </header>

        <section className="account-card">
          <div className="account-heading">
            <h1>{signup ? "Create your account" : "Welcome back"}</h1>
            <p>
              {invitation
                ? (signup ? "Create an account to join the invited group." : "Sign in to join the invited group.")
                : signup
                  ? "Set your food preferences before your first order."
                  : "Sign in to order food with Genie."}
            </p>
          </div>

          <form onSubmit={submit}>
            <label className="field">
              Email
              <input
                type="email"
                required
                autoComplete="email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                placeholder="you@example.com"
              />
            </label>

            <label className="field">
              Password
              <input
                type="password"
                autoComplete={signup ? "new-password" : "current-password"}
                minLength={signup ? 12 : undefined}
                maxLength={128}
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
              {signup && <small>At least 12 characters.</small>}
            </label>

            {signup && (
              <ProfileFields value={profile} onChange={setProfile} />
            )}

            {error && (
              <p className="form-error" role="alert">{error}</p>
            )}

            <button
              className="primary-button"
              type="submit"
              disabled={pending || (signup && !profile.city)}
            >
              {pending
                ? "Please wait..."
                : signup
                  ? "Create account"
                  : "Sign in"}
            </button>
          </form>

          <p className="account-switch">
            {signup ? "Already have an account?" : "New to Twiggy Genie?"}
            {" "}
            <button
              type="button"
              disabled={pending}
              onClick={() => {
                setMode(signup ? "login" : "signup");
                setPassword("");
                setError("");
              }}
            >
              {signup ? "Sign in" : "Create an account"}
            </button>
          </p>
        </section>

        <p className="simulation-note">
          Demo platform. Orders and delivery are simulated.
        </p>
      </div>
    </main>
  );
}
