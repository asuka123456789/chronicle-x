import { useCallback, useEffect, useRef, useState } from "react";

import { ApiRequestError } from "../api/client";
import type { LifeEvent } from "../types";

export type EventSelectionSource =
  | "event_browser"
  | "semantic_search"
  | "report_citation"
  | "report_omission"
  | "report_narrative";

export type EventSelectionOrigin = {
  source: EventSelectionSource;
  label: string;
  returnLabel?: string;
  returnTargetId?: string;
};

export type EventDetailStatus = "idle" | "loading" | "ready" | "not_found" | "error";

export type EventDetailState =
  | { status: "idle"; eventId: null; event: null; errorMessage: null }
  | { status: "loading"; eventId: string; event: null; errorMessage: null }
  | { status: "ready"; eventId: string; event: LifeEvent; errorMessage: null }
  | { status: "not_found"; eventId: string; event: null; errorMessage: string }
  | { status: "error"; eventId: string; event: null; errorMessage: string };

export type EventSelectionSnapshot = {
  selectedEventId: string | null;
  selectionOrigin: EventSelectionOrigin | null;
  detailState: EventDetailState;
};

export type EventSelectionClient = {
  event: (eventId: string, signal?: AbortSignal) => Promise<LifeEvent>;
};

export type EventSelectionController = {
  getSnapshot: () => EventSelectionSnapshot;
  subscribe: (listener: () => void) => () => void;
  setCurrentPageEvents: (events: LifeEvent[]) => void;
  seedInitialSelection: (event: LifeEvent | null) => void;
  selectEvent: (
    eventId: string,
    origin?: EventSelectionOrigin | null,
    cachedEvent?: LifeEvent | null,
  ) => void;
  retry: () => void;
  dispose: () => void;
};

const IDLE_DETAIL_STATE: EventDetailState = {
  status: "idle",
  eventId: null,
  event: null,
  errorMessage: null,
};

export function createEventSelectionController(
  client: EventSelectionClient,
  initialPageEvents: LifeEvent[] = [],
): EventSelectionController {
  let snapshot: EventSelectionSnapshot = {
    selectedEventId: null,
    selectionOrigin: null,
    detailState: IDLE_DETAIL_STATE,
  };
  let currentPageEvents: LifeEvent[] = initialPageEvents;
  let hasExplicitSelection = false;
  let requestSeq = 0;
  let activeAbortController: AbortController | null = null;
  const listeners = new Set<() => void>();

  function emit(next: EventSelectionSnapshot) {
    snapshot = next;
    for (const listener of listeners) {
      listener();
    }
  }

  function abortInFlight() {
    if (activeAbortController) {
      activeAbortController.abort();
      activeAbortController = null;
    }
  }

  function fetchEventById(eventId: string, origin: EventSelectionOrigin | null) {
    requestSeq += 1;
    const seq = requestSeq;
    abortInFlight();

    const controller = new AbortController();
    activeAbortController = controller;

    emit({
      selectedEventId: eventId,
      selectionOrigin: origin,
      detailState: {
        status: "loading",
        eventId,
        event: null,
        errorMessage: null,
      },
    });

    void client
      .event(eventId, controller.signal)
      .then((fetchedEvent) => {
        if (seq !== requestSeq || controller.signal.aborted) {
          return;
        }
        if (activeAbortController === controller) {
          activeAbortController = null;
        }
        emit({
          selectedEventId: eventId,
          selectionOrigin: origin,
          detailState: {
            status: "ready",
            eventId: fetchedEvent.id,
            event: fetchedEvent,
            errorMessage: null,
          },
        });
      })
      .catch((error: unknown) => {
        if (seq !== requestSeq || controller.signal.aborted || isAbortError(error)) {
          return;
        }
        if (activeAbortController === controller) {
          activeAbortController = null;
        }
        if (isNotFoundError(error)) {
          emit({
            selectedEventId: eventId,
            selectionOrigin: origin,
            detailState: {
              status: "not_found",
              eventId,
              event: null,
              errorMessage: error.message,
            },
          });
          return;
        }
        emit({
          selectedEventId: eventId,
          selectionOrigin: origin,
          detailState: {
            status: "error",
            eventId,
            event: null,
            errorMessage: error instanceof Error ? error.message : "Unable to load event detail.",
          },
        });
      });
  }

  return {
    getSnapshot: () => snapshot,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    setCurrentPageEvents: (events) => {
      currentPageEvents = events;
    },
    seedInitialSelection: (event) => {
      if (hasExplicitSelection || snapshot.selectedEventId !== null || !event) {
        return;
      }
      emit({
        selectedEventId: event.id,
        selectionOrigin: null,
        detailState: {
          status: "ready",
          eventId: event.id,
          event,
          errorMessage: null,
        },
      });
    },
    selectEvent: (eventId, origin = null, cachedEvent = null) => {
      hasExplicitSelection = true;
      const normalizedOrigin = origin ?? null;
      const resolvedCached =
        (cachedEvent && cachedEvent.id === eventId ? cachedEvent : null) ??
        currentPageEvents.find((event) => event.id === eventId) ??
        (snapshot.detailState.status === "ready" && snapshot.detailState.event.id === eventId
          ? snapshot.detailState.event
          : null);

      if (resolvedCached) {
        requestSeq += 1;
        abortInFlight();
        emit({
          selectedEventId: eventId,
          selectionOrigin: normalizedOrigin,
          detailState: {
            status: "ready",
            eventId: resolvedCached.id,
            event: resolvedCached,
            errorMessage: null,
          },
        });
        return;
      }

      fetchEventById(eventId, normalizedOrigin);
    },
    retry: () => {
      if (!snapshot.selectedEventId) {
        return;
      }
      hasExplicitSelection = true;
      fetchEventById(snapshot.selectedEventId, snapshot.selectionOrigin);
    },
    dispose: () => {
      requestSeq += 1;
      abortInFlight();
      listeners.clear();
    },
  };
}

export function useEventSelection(client: EventSelectionClient, currentPageEvents: LifeEvent[]) {
  const controllerRef = useRef<EventSelectionController | null>(null);
  if (!controllerRef.current) {
    controllerRef.current = createEventSelectionController(client, currentPageEvents);
  }
  const controller = controllerRef.current;

  controller.setCurrentPageEvents(currentPageEvents);

  const [snapshot, setSnapshot] = useState<EventSelectionSnapshot>(() => controller.getSnapshot());

  useEffect(() => {
    setSnapshot(controller.getSnapshot());
    const unsubscribe = controller.subscribe(() => {
      setSnapshot(controller.getSnapshot());
    });
    return () => {
      unsubscribe();
    };
  }, [controller]);

  useEffect(() => {
    return () => {
      controller.dispose();
    };
  }, [controller]);

  const selectEvent = useCallback(
    (eventId: string, origin?: EventSelectionOrigin | null, cachedEvent?: LifeEvent | null) => {
      controller.selectEvent(eventId, origin, cachedEvent);
    },
    [controller],
  );

  const seedInitialSelection = useCallback(
    (event: LifeEvent | null) => {
      controller.seedInitialSelection(event);
    },
    [controller],
  );

  const retry = useCallback(() => {
    controller.retry();
  }, [controller]);

  return {
    selectedEventId: snapshot.selectedEventId,
    selectionOrigin: snapshot.selectionOrigin,
    detailState: snapshot.detailState,
    selectEvent,
    seedInitialSelection,
    retry,
  };
}

function isAbortError(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

function isNotFoundError(error: unknown): error is ApiRequestError {
  return error instanceof ApiRequestError && error.status === 404;
}
