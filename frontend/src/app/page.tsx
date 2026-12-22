"use client";

import {
  useEffect,
  useState,
  type FormEvent,
} from "react";

import { GenieWorkspace } from "@/components/genie/workspace";
import { AuthScreen } from "@/components/account/auth-screen";
import { ProfileFields } from "@/components/account/profile-fields";

import {
  accountApi,
  ApiError,
  profileInputSchema,
  readableError,
  type ProfileInput,
  type User,
} from "@/lib/api";

function SignedIn({
  user,
  onUserChange,
  onSignOut,
  onBack,
}: {
  user: User;
  onUserChange: (user: User) => void;
  onSignOut: (notice?: string) => void;
  onBack: () => void;
}) {
  const initialProfile = profileInputSchema.parse(user.profile);
  const [profile, setProfile] = useState<ProfileInput>(initialProfile);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    setPending(true);
    setError("");
    setNotice("");

    try {
      const updated = await accountApi.updateProfile(profile);

      onUserChange({
        ...user,
        profile: updated,
      });

      setNotice("Your preferences have been saved.");
    } catch (reason) {
      setError(readableError(reason));
    } finally {
      setPending(false);
    }
  }

  async function signOut() {
    setPending(true);

    try {
      await accountApi.logout();
      onSignOut();
    } catch (reason) {
      if (
        reason instanceof ApiError &&
        reason.code === "REVOCATION_UNVERIFIED"
      ) {
        onSignOut(reason.message);
      } else {
        setError(readableError(reason));
      }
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
          <button className="text-button" onClick={onBack}>
            Back to Genie
          </button>
          <div className="account-heading">
            <h1>Your food preferences</h1>
            <p>{user.email}</p>
          </div>

          <form onSubmit={save}>
            <ProfileFields value={profile} onChange={setProfile} />

            {error && <p role="alert" className="form-error">{error}</p>}
            {notice && <p role="status" className="form-success">{notice}</p>}

            <button
              className="primary-button"
              disabled={pending}
              type="submit"
            >
              Save preferences
            </button>
          </form>

          <button
            className="secondary-button"
            disabled={pending}
            onClick={signOut}
            type="button"
          >
            Sign out
          </button>
        </section>
      </div>
    </main>
  );
}

export default function Home() {
  const [user, setUser] = useState<User | null>(null);
  const [showProfile, setShowProfile] = useState(false);
  const [loading, setLoading] = useState(true);
  const [failure, setFailure] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    const controller = new AbortController();

    accountApi.me(controller.signal)
      .then(setUser)
      .catch((error) => {
        if (controller.signal.aborted) return;

        if (!(error instanceof ApiError && error.status === 401)) {
          setFailure(readableError(error));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, []);

  if (loading) {
    return <main className="loading-page">Loading Twiggy Genie...</main>;
  }

  if (failure) {
    return (
      <main className="loading-page">
        <p role="alert">{failure}</p>
        <button
          className="secondary-button"
          onClick={() => window.location.reload()}
        >
          Try again
        </button>
      </main>
    );
  }

  if (!user) {
    return (
      <>
        {notice && <p className="notification" role="status">{notice}</p>}
        <AuthScreen onAuthenticated={(account) => {
          setNotice("");
          setUser(account);
        }} />
      </>
    );
  }

  function signedOut(message?: string) {
    setUser(null);
    setShowProfile(false);
    setNotice(message ?? "");
  }

  if (!showProfile) {
    return (
      <GenieWorkspace
        key={user.user_id}
        user={user}
        onProfile={() => setShowProfile(true)}
        onSignOut={signedOut}
      />
    );
  }

  return (
    <SignedIn
      key={user.user_id}
      user={user}
      onUserChange={setUser}
      onBack={() => setShowProfile(false)}
      onSignOut={signedOut}
    />
  );
}
