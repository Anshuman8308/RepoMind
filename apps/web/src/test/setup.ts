import "@testing-library/jest-dom/vitest";

import { afterEach, vi } from "vitest";
import { cleanup } from "@testing-library/react";

// Node 25+ ships its own global `localStorage`, which shadows jsdom's and does
// not persist without --localstorage-file. Give tests a working in-memory
// Storage so they behave the same on every Node version CI or a laptop runs.
function memoryStorage(): Storage {
  let items = new Map<string, string>();
  return {
    get length() {
      return items.size;
    },
    clear: () => {
      items = new Map();
    },
    getItem: (key: string) => items.get(key) ?? null,
    key: (index: number) => Array.from(items.keys())[index] ?? null,
    removeItem: (key: string) => {
      items.delete(key);
    },
    setItem: (key: string, value: string) => {
      items.set(key, String(value));
    },
  };
}

function storageWorks(): boolean {
  try {
    window.localStorage.setItem("__probe__", "1");
    const ok = window.localStorage.getItem("__probe__") === "1";
    window.localStorage.removeItem("__probe__");
    return ok;
  } catch {
    return false;
  }
}

if (!storageWorks()) {
  const storage = memoryStorage();
  Object.defineProperty(window, "localStorage", { configurable: true, value: storage });
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: storage });
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
