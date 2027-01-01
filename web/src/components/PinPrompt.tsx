"use client";

import type { UseMutationResult } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError } from "@/lib/api";
import { storedPin, storePin } from "@/lib/pin";

import { Banner, buttonClass, Dialog, inputClass, primaryButtonClass } from "./ui";

/** Runs a PIN-protected change: with the tab's saved PIN, or after asking for it (and again if it's wrong). */
export type PinnedSubmit<M> = (build: (pin: string) => M, onDone?: () => void) => void;

export function usePinned<M>(mutation: UseMutationResult<unknown, Error, M>) {
  const [pending, setPending] = useState<((pin: string) => M) | null>(null);
  const [pin, setPin] = useState("");
  const [error, setError] = useState<string | null>(null);

  const run = (build: (pin: string) => M, p: string, onDone?: () => void) => {
    setError(null);
    mutation.mutate(build(p), {
      onSuccess: () => {
        storePin(p);
        setPending(null);
        onDone?.();
      },
      onError: (e) => {
        const status = e instanceof ApiError ? e.status : 0;
        if (status === 401 || status === 423) {
          storePin(null);
          setPin("");
          setPending(() => build);
        }
        setError(e.message);
      },
    });
  };

  /** Run a change with the tab's saved PIN, or ask for one first. */
  const submit = (build: (pin: string) => M, onDone?: () => void) => {
    const p = storedPin();
    if (p) run(build, p, onDone);
    else {
      setPin("");
      setError(null);
      setPending(() => build);
    }
  };

  const dialog = (
    <Dialog open={pending !== null} title="Control PIN" onClose={() => !mutation.isPending && setPending(null)}>
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (pending && pin) run(pending, pin);
        }}
      >
        <input
          className={inputClass}
          type="password"
          inputMode="numeric"
          autoComplete="off"
          autoFocus
          value={pin}
          onChange={(e) => setPin(e.target.value)}
          aria-label="Control PIN"
        />
        {error ? <Banner tone="bad">{error}</Banner> : null}
        <div className="flex justify-end gap-2">
          <button type="button" className={buttonClass} onClick={() => setPending(null)}>
            Cancel
          </button>
          <button type="submit" className={primaryButtonClass} disabled={!pin || mutation.isPending}>
            {mutation.isPending ? "Saving…" : "Continue"}
          </button>
        </div>
      </form>
    </Dialog>
  );
  return {
    submit,
    dialog,
    error: pending ? null : error,
    clearError: () => setError(null),
    busy: mutation.isPending,
  };
}
