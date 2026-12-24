"use client";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";

import { ApiError, apiRequest, readableError } from "./api";
import { genieApi } from "./genie-api";

import {
  cartSchema,
  checkoutPreviewSchema,
  toolCompletedSchema,
  type Cart,
  type CartBudgetQuote,
  type BudgetApprovalChoice,
  type Conversation,
  type GenieEvent,
  type Turn,
  type TurnRequest,
} from "./genie-contracts";

import { followTurn } from "./genie-stream";

import {
  workspaceSchema,
  type Workspace,
} from "./workspace-contract";

type PendingSubmission = {
  conversationId: string;
  request: TurnRequest;
};

export function useGenie() {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [events, setEvents] = useState<Record<string, GenieEvent[]>>({});
  const [cart, setCart] = useState<Cart | null>(null);
  const [budgetQuote, setBudgetQuote] =
    useState<CartBudgetQuote | null>(null);
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [pending, setPending] = useState<PendingSubmission | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const locked = useRef(false);
  const operationEpoch = useRef(0);
  const operation = useRef<AbortController | null>(null);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    const [list, snapshot, currentCart] = await Promise.all([
      genieApi.conversations(signal),
      apiRequest("/api/commerce/genie/workspace", workspaceSchema, { signal }),
      genieApi.cart(signal),
    ]);

    signal?.throwIfAborted();

    setConversations(list);
    setWorkspace(snapshot);
    setCart(currentCart);

    return { list, snapshot };
  }, []);

  const collectEvent = useCallback((
    turnId: string,
    event: GenieEvent,
    live: boolean,
  ) => {
    setEvents((previous) => {
      const existing = previous[turnId] ?? [];

      if (existing.some((item) => item.sequence === event.sequence)) {
        return previous;
      }

      return {
        ...previous,
        [turnId]: [...existing, event].sort(
          (a, b) => a.sequence - b.sequence,
        ),
      };
    });

    if (!live) return;

    if (event.event_type === "tool_completed") {
      const completed = toolCompletedSchema.safeParse(event.payload);

      if (
        completed.success &&
        ["view_cart", "add_to_cart", "update_cart"].includes(
          completed.data.name,
        )
      ) {
        const parsed = cartSchema.safeParse(completed.data.result);

        if (parsed.success) {
          setCart(parsed.data);
        }
      }
    }

    if (event.event_type === "checkout_preview") {
      const preview = checkoutPreviewSchema.safeParse(event.payload);

      if (preview.success) {
        setCart(preview.data.preview.cart);
      }
    }
  }, []);

  const loadHistory = useCallback(async (
    id: string,
    signal?: AbortSignal,
  ) => {
    const history = await genieApi.history(id, signal);

    signal?.throwIfAborted();

    setTurns(history.turns);

    return history;
  }, []);

  const watchTurn = useCallback(async (
    conversationId: string,
    turnId: string,
    signal: AbortSignal,
  ) => {
    try {
      await followTurn(conversationId, turnId, {
        signal,
        onEvent: (event) => collectEvent(turnId, event, true),
      });
    } finally {
      if (!signal.aborted) {
        await Promise.all([
          loadHistory(conversationId, signal),
          refresh(signal),
        ]);
      }
    }
  }, [collectEvent, loadHistory, refresh]);

  const openConversation = useCallback(async (
    id: string,
    signal: AbortSignal,
  ) => {
    setActiveId(id);
    setTurns([]);

    const history = await loadHistory(id, signal);
    const running = history.turns.find(
      (turn) => turn.status === "RUNNING",
    );

    if (running) {
      await watchTurn(id, running.id, signal);
    }
  }, [loadHistory, watchTurn]);

  useEffect(() => {
    const controller = new AbortController();

    async function initialize() {
      try {
        const { list, snapshot } = await refresh(controller.signal);

        const id =
          snapshot.running_turn?.conversation_id ??
          snapshot.checkout?.conversation_id ??
          list[0]?.id;

        if (id) {
          await openConversation(id, controller.signal);
        }
      } catch (reason) {
        if (!controller.signal.aborted) {
          setError(readableError(reason));
        }
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      }
    }

    void initialize();

    return () => {
      controller.abort();
      operation.current?.abort();
    };
  }, [openConversation, refresh]);

  useEffect(() => {
    if (loading) return;

    const controller = new AbortController();
    let polling = false;

    const timer = window.setInterval(async () => {
      if (
        locked.current ||
        polling ||
        document.visibilityState !== "visible"
      ) {
        return;
      }

      polling = true;
      const epoch = operationEpoch.current;

      try {
        const [data, currentCart] = await Promise.all([
          apiRequest(
            "/api/commerce/genie/workspace",
            workspaceSchema,
            { signal: controller.signal },
          ),
          genieApi.cart(controller.signal),
        ]);

        if (
          !controller.signal.aborted &&
          !locked.current &&
          epoch === operationEpoch.current
        ) {
          setWorkspace(data);
          setCart(currentCart);
        }
      } catch {
        // Preserve the last verified snapshot on temporary failure.
      } finally {
        polling = false;
      }
    }, 5000);

    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, [loading]);

  const run = useCallback(async (
    task: (signal: AbortSignal) => Promise<void>,
  ) => {
    if (locked.current) return;

    locked.current = true;
    operationEpoch.current += 1;

    const controller = new AbortController();

    operation.current = controller;

    setBusy(true);
    setError("");

    try {
      await task(controller.signal);
    } catch (reason) {
      if (!controller.signal.aborted) {
        setError(readableError(reason));
      }
    } finally {
      locked.current = false;

      if (operation.current === controller) {
        operation.current = null;
      }

      if (!controller.signal.aborted) {
        setBusy(false);
      }
    }
  }, []);

  async function executeSubmission(
    submission: PendingSubmission,
    signal: AbortSignal,
  ) {
    setPending(submission);

    let accepted;

    try {
      accepted = await genieApi.submitTurn(
        submission.conversationId,
        submission.request,
      );
    } catch (reason) {
      if (reason instanceof ApiError && reason.status < 500) {
        setPending(null);
      }

      throw reason;
    }

    setPending(null);

    await loadHistory(submission.conversationId, signal);
    await watchTurn(
      submission.conversationId,
      accepted.turn_id,
      signal,
    );
  }

  function submit(request: TurnRequest) {
    return run(async (signal) => {
      if (pending) {
        throw new Error("Verify the previous submission first");
      }

      let id = activeId;

      if (!id) {
        const created = await genieApi.createConversation();

        id = created.id;
        setActiveId(id);
        setConversations((previous) => [created, ...previous]);
        setTurns([]);
      }

      await executeSubmission(
        { conversationId: id, request },
        signal,
      );
    });
  }

  function retrySubmission() {
    if (!pending) return Promise.resolve();

    return run(async (signal) => {
      await executeSubmission(pending, signal);
    });
  }

  return {
    conversations,
    activeId,
    turns,
    events,
    cart,
    budgetQuote,
    workspace,
    pending,
    loading,
    busy,
    error,
    submit,
    retrySubmission,

    newConversation: () => run(async () => {
      const created = await genieApi.createConversation();

      setConversations((previous) => [created, ...previous]);
      setActiveId(created.id);
      setTurns([]);
    }),

    selectConversation: (id: string) =>
      run((signal) => openConversation(id, signal)),

    loadActivity: (turn: Turn) =>
      run(async (signal) => {
        await followTurn(turn.conversation_id, turn.id, {
          signal,
          onEvent: (event) => collectEvent(turn.id, event, false),
        });
      }),

    reload: () => run(async (signal) => {
      const { snapshot } = await refresh(signal);

      if (snapshot.running_turn) {
        await openConversation(
          snapshot.running_turn.conversation_id,
          signal,
        );
      } else if (activeId) {
        await loadHistory(activeId, signal);
      }
    }),

    updateQuantity: (dishId: string, quantity: number) =>
      run(async (signal) => {
        if (!cart || budgetQuote) return;

        const item = cart.items.find(
          (line) => line.dish_id === dishId,
        );

        if (!item || quantity === item.quantity) return;

        try {
          if (quantity > item.quantity) {
            const result = await genieApi.requestCartChange(
              "set_quantity",
              dishId,
              quantity,
              cart.version,
            );

            if (result.status === "budget_required") {
              setBudgetQuote(result.quote);
            } else {
              setCart(result.cart);
            }
          } else {
            setCart(await genieApi.updateQuantity(
              dishId,
              quantity,
              cart.version,
            ));
          }
        } finally {
          await refresh(signal);
        }
      }),

    addRecommendation: (
      turnId: string,
      searchCallId: string,
      dishId: string,
    ) =>
      run(async (signal) => {
        if (!cart || budgetQuote) return;

        try {
          const result = await genieApi.addRecommendation(
            turnId,
            searchCallId,
            dishId,
            cart.version,
          );

          if (result.status === "budget_required") {
            setBudgetQuote(result.quote);
          } else {
            setCart(result.cart);
          }
        } finally {
          await refresh(signal);
        }
      }),

    approveBudget: (choice: BudgetApprovalChoice) =>
      run(async (signal) => {
        if (!budgetQuote) return;

        try {
          setCart(await genieApi.approveCartChange(
            budgetQuote.approval_token,
            choice,
          ));
        } finally {
          setBudgetQuote(null);
          await refresh(signal);
        }
      }),

    declineBudget: () => setBudgetQuote(null),

    clearCart: () => run(async (signal) => {
      if (!cart) return;

      try {
        setCart(await genieApi.clearCart(cart.version));
      } finally {
        await refresh(signal);
      }
    }),
  };
}
