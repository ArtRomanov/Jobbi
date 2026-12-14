import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import {
  getApplication,
  type ApplicationDetail,
} from "@/entities/application";
import {
  getChatHistory,
  clearChatHistory,
  sendChatMessage,
  getChatDraft,
  type ChangeCard,
  type ChatMessage,
} from "@/entities/chat";
import {
  ChatWindow,
  ChatInput,
  CvPageCounterProvider,
  QuickActionBar,
  mergeCardStates,
  replaceCardInMessages,
} from "@/features/chat-interface";
import { countCvPdfPages } from "@/features/cv-pdf";
import { Button, colors, fonts, useToast } from "@/shared/ui";

/**
 * Chat page scoped to a single application.
 * This is a `page/` because it maps to the /applications/:id/chat route
 * and composes entities + features into a full-screen view.
 */
export function ChatPage() {
  const { id: applicationId } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const location = useLocation();
  const { showToast } = useToast();
  // Read once: the router state is cleared below, so a reload does not re-fill
  const [draft] = useState(() => getChatDraft(location.state) ?? undefined);

  const [application, setApplication] = useState<ApplicationDetail | null>(
    null,
  );
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isLoadingApp, setIsLoadingApp] = useState(true);
  const [isLoadingHistory, setIsLoadingHistory] = useState(true);
  const [streamingContent, setStreamingContent] = useState<string | null>(null);
  const [isSending, setIsSending] = useState(false);
  const [showClearConfirm, setShowClearConfirm] = useState(false);
  // Text of a failed send, put back into the input (a new key remounts it)
  const [restored, setRestored] = useState<{ text: string; key: number } | null>(
    null,
  );

  // Keep a ref to the abort controller so we can cancel on unmount
  const abortRef = useRef<AbortController | null>(null);
  // Text of the reply being streamed, and whether it already moved into `messages`
  const streamedTextRef = useRef("");
  const replyCommittedRef = useRef(false);

  // Fetch application detail and chat history in parallel on mount
  useEffect(() => {
    if (!applicationId) return;

    let cancelled = false;

    const fetchData = async (): Promise<void> => {
      try {
        const [app, history] = await Promise.all([
          getApplication(applicationId),
          getChatHistory(applicationId),
        ]);
        if (!cancelled) {
          setApplication(app);
          setMessages(history);
        }
      } catch (err: unknown) {
        if (!cancelled) {
          showToast(
            err instanceof Error ? err.message : "Failed to load chat",
            "error",
          );
        }
      } finally {
        if (!cancelled) {
          setIsLoadingApp(false);
          setIsLoadingHistory(false);
        }
      }
    };

    void fetchData();

    return () => {
      cancelled = true;
    };
  }, [applicationId, showToast]);

  // Drop the draft from history state (same URL), so a reload or Back does not pre-fill again
  const { pathname, search, hash } = location;
  const hasClearedDraftRef = useRef(false);
  useEffect(() => {
    if (draft === undefined || hasClearedDraftRef.current) return;
    hasClearedDraftRef.current = true;
    navigate({ pathname, search, hash }, { replace: true, state: null });
  }, [draft, navigate, pathname, search, hash]);

  // Clean up abort controller on unmount
  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const handleSend = useCallback(
    (content: string) => {
      if (!applicationId || isSending) return;

      setIsSending(true);
      setStreamingContent("");
      streamedTextRef.current = "";
      replyCommittedRef.current = false;

      // Optimistically add user message to the list
      const optimisticUserMsg: ChatMessage = {
        id: `temp-${Date.now()}`,
        application_id: applicationId,
        role: "user",
        content,
        created_at: new Date().toISOString(),
        cards: [],
      };
      setMessages((prev) => [...prev, optimisticUserMsg]);

      // Re-fetch history to get persisted messages from the server
      const reloadHistory = (): void => {
        getChatHistory(applicationId)
          // A card decided while the reload was in flight keeps its new state
          .then((history) =>
            setMessages((prev) => mergeCardStates(prev, history)),
          )
          .catch(() => {
            // History refresh failed — keep optimistic messages
          });
      };

      abortRef.current = sendChatMessage(applicationId, content, {
        onToken: (token) => {
          streamedTextRef.current += token;
          setStreamingContent((prev) => (prev ?? "") + token);
        },
        onReply: (text) => {
          // The server changed text it already streamed: show what it saved
          streamedTextRef.current = text;
          setStreamingContent(text);
        },
        onCards: (cards) => {
          // The backend always sends `cards` before `done`, often as []
          const messageId = cards[0]?.message_id;
          if (!messageId) return;
          // The text is complete by now: move the reply into `messages` under its
          // persisted id, so the history reload keeps the same React keys and an
          // Accept/Reject started before `done` keeps its state.
          replyCommittedRef.current = true;
          setMessages((prev) => [
            ...prev,
            {
              id: messageId,
              application_id: applicationId,
              role: "assistant",
              content: streamedTextRef.current,
              created_at: new Date().toISOString(),
              cards,
            },
          ]);
          setStreamingContent(null);
        },
        onDone: () => {
          // Keep the finished reply on screen until the history reload replaces it
          const text = streamedTextRef.current;
          if (!replyCommittedRef.current && text !== "") {
            setMessages((prev) => [
              ...prev,
              {
                id: `temp-reply-${Date.now()}`,
                application_id: applicationId,
                role: "assistant",
                content: text,
                created_at: new Date().toISOString(),
                cards: [],
              },
            ]);
          }
          setStreamingContent(null);
          setIsSending(false);
          reloadHistory();
        },
        onError: (detail) => {
          setStreamingContent(null);
          setIsSending(false);
          showToast(detail, "error");
          if (!replyCommittedRef.current) {
            // The server deletes the user message of a failed send: drop it
            // here too and give the text back, so the user can send it again
            setMessages((prev) =>
              prev.filter((m) => m.id !== optimisticUserMsg.id),
            );
            setRestored((prev) => ({ text: content, key: (prev?.key ?? 0) + 1 }));
          }
          // The reply may have been saved before the failure (e.g. the
          // connection broke after the server finished): show what it has
          if (streamedTextRef.current !== "" || replyCommittedRef.current) {
            reloadHistory();
          }
        },
      });
    },
    [applicationId, isSending, showToast],
  );

  // A card was decided (or found stale): swap it into its message
  const handleCardUpdated = useCallback((card: ChangeCard) => {
    setMessages((prev) => replaceCardInMessages(prev, card));
  }, []);

  const handleClearHistory = useCallback(async (): Promise<void> => {
    if (!applicationId) return;

    try {
      await clearChatHistory(applicationId);
      setMessages([]);
      setShowClearConfirm(false);
      showToast("Chat history cleared.", "success");
    } catch (err: unknown) {
      showToast(
        err instanceof Error ? err.message : "Failed to clear history",
        "error",
      );
    }
  }, [applicationId, showToast]);

  if (!applicationId) {
    return null;
  }

  const hasCv = Boolean(application?.cv_id);
  const companyName = application?.company_name ?? "";
  const roleTitle = application?.role_title ?? "";

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        height: "calc(100vh - 64px)",
        fontFamily: fonts.base,
      }}
    >
      {/* Blinking cursor animation */}
      <style>{`
        @keyframes blink {
          0%, 100% { opacity: 1; }
          50% { opacity: 0; }
        }
      `}</style>

      {/* Header */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "0.75rem 1rem",
          borderBottom: `1px solid ${colors.borderLight}`,
          backgroundColor: colors.bgCard,
          flexShrink: 0,
          gap: "0.75rem",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "0.75rem", minWidth: 0 }}>
          <button
            onClick={() => navigate("/dashboard")}
            aria-label="Back to dashboard"
            style={{
              background: "none",
              border: "none",
              cursor: "pointer",
              padding: "0.25rem",
              fontSize: "1.25rem",
              color: colors.textMuted,
              lineHeight: 1,
              flexShrink: 0,
            }}
          >
            &#x2190;
          </button>
          <div style={{ minWidth: 0 }}>
            {isLoadingApp ? (
              <span style={{ fontSize: "0.875rem", color: colors.textMuted }}>
                Loading...
              </span>
            ) : (
              <>
                <h1
                  style={{
                    margin: 0,
                    fontSize: "1rem",
                    fontWeight: 600,
                    color: colors.textPrimary,
                    whiteSpace: "nowrap",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                  }}
                >
                  {companyName} &mdash; {roleTitle}
                </h1>
                <span
                  style={{
                    fontSize: "0.75rem",
                    color: colors.textMuted,
                  }}
                >
                  {application?.cv_name ?? "No CV linked"}
                </span>
              </>
            )}
          </div>
        </div>

        <div style={{ display: "flex", gap: "0.5rem", flexShrink: 0 }}>
          {showClearConfirm ? (
            <>
              <Button
                variant="secondary"
                style={{
                  color: colors.error,
                  borderColor: colors.error,
                  fontSize: "0.75rem",
                  padding: "0.25rem 0.75rem",
                }}
                onClick={() => void handleClearHistory()}
              >
                Confirm
              </Button>
              <Button
                variant="secondary"
                style={{
                  fontSize: "0.75rem",
                  padding: "0.25rem 0.75rem",
                }}
                onClick={() => setShowClearConfirm(false)}
              >
                Cancel
              </Button>
            </>
          ) : (
            <Button
              variant="secondary"
              style={{
                fontSize: "0.75rem",
                padding: "0.25rem 0.75rem",
              }}
              onClick={() => setShowClearConfirm(true)}
              disabled={messages.length === 0}
            >
              Clear History
            </Button>
          )}
        </div>
      </div>

      {/* Messages area */}
      {/* Whole-CV cards count the new CV's PDF pages (2-page limit). */}
      <CvPageCounterProvider counter={countCvPdfPages}>
        <ChatWindow
          applicationId={applicationId}
          messages={messages}
          streamingContent={streamingContent}
          isLoading={isLoadingHistory}
          onCardUpdated={handleCardUpdated}
        />
      </CvPageCounterProvider>

      {/* Quick actions */}
      {!isLoadingApp && application && (
        <QuickActionBar
          onAction={handleSend}
          hasCv={hasCv}
          disabled={isSending}
          companyName={companyName}
          roleTitle={roleTitle}
        />
      )}

      {/* Input */}
      <ChatInput
        key={restored?.key ?? 0}
        onSend={handleSend}
        disabled={isSending}
        draft={restored?.text ?? draft}
      />
    </div>
  );
}
