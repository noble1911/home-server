import { useRef, useState, useCallback, useEffect } from 'react'
import { useConversationStore } from '../stores/conversationStore'
import { useApprovalStore } from '../stores/approvalStore'
import { streamSSE } from '../services/sse'
import type { ChatStreamEvent, Message } from '../types/conversation'

const TOOL_LABELS: Record<string, string> = {
  claude_code: 'Running Claude Code...',
  web_search: 'Searching the web...',
  weather: 'Checking weather...',
  home_assistant: 'Controlling smart home...',
  list_ha_entities: 'Looking up devices...',
  phone_location: 'Checking location...',
  remember_fact: 'Remembering that...',
  recall_facts: 'Recalling what I know...',
  get_user: 'Looking up user info...',
  radarr: 'Searching movies...',
  sonarr: 'Searching TV shows...',
  books: 'Searching books...',
  jellyfin: 'Checking media library...',
  immich: 'Searching photos...',
  google_calendar: 'Checking calendar...',
  gmail: 'Working on email...',
  send_to_kindle: 'Sending to your Kindle...',
  server_health: 'Checking server health...',
  storage_monitor: 'Checking storage...',
  whatsapp: 'Sending WhatsApp message...',
}

function getToolLabel(name: string): string {
  return TOOL_LABELS[name] || `Using ${name.replace(/_/g, ' ')}...`
}

export interface ImagePayload {
  data: string      // raw base64 (no data URI prefix)
  mediaType: string  // e.g. "image/jpeg"
}

export interface UseChatStreamReturn {
  sendMessage: (content: string, image?: ImagePayload, mode?: 'butler' | 'claude_code') => void
  cancelStream: () => void
  isStreaming: boolean
  error: string | null
}

export function useChatStream(): UseChatStreamReturn {
  const { addMessage, updateMessage, setVoiceStatus } = useConversationStore()
  const abortRef = useRef<AbortController | null>(null)
  // Butler-mode reply still streaming, if any — see the unmount effect.
  const inFlightRef = useRef<string | null>(null)
  const [isStreaming, setIsStreaming] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const cancelStream = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
    setIsStreaming(false)
    setVoiceStatus('idle')
  }, [setVoiceStatus])

  // Abort on unmount. The server keeps generating and saves the reply to
  // history, so flag the placeholder as pending and Home picks it up later.
  useEffect(() => () => {
    if (inFlightRef.current) {
      useConversationStore.getState().updateMessage(inFlightRef.current, {
        pending: true,
        toolStatus: 'Still working on it...',
      })
      inFlightRef.current = null
    }
    abortRef.current?.abort()
  }, [])

  const sendMessage = useCallback((content: string, image?: ImagePayload, mode: 'butler' | 'claude_code' = 'butler') => {
    // Abort any in-flight stream
    abortRef.current?.abort()

    setError(null)
    setIsStreaming(true)
    setVoiceStatus('processing')

    const isClaudeCode = mode === 'claude_code'
    const endpoint = isClaudeCode ? '/chat/claude-code/stream' : '/chat/stream'

    const userMessage: Message = {
      id: crypto.randomUUID(),
      role: 'user',
      content,
      type: 'text',
      timestamp: new Date().toISOString(),
      imageDataUrl: image ? `data:${image.mediaType};base64,${image.data}` : undefined,
      source: isClaudeCode ? 'claude_code' : undefined,
    }
    addMessage(userMessage)

    const assistantId = crypto.randomUUID()
    const assistantMessage: Message = {
      id: assistantId,
      role: 'assistant',
      content: '',
      type: 'text',
      timestamp: new Date().toISOString(),
      source: isClaudeCode ? 'claude_code' : undefined,
    }
    addMessage(assistantMessage)

    const controller = new AbortController()
    abortRef.current = controller
    // Only /chat/stream finishes server-side after a disconnect.
    inFlightRef.current = isClaudeCode ? null : assistantId
    const settle = () => {
      if (inFlightRef.current === assistantId) inFlightRef.current = null
    }

    let accumulated = ''

    streamSSE<ChatStreamEvent>(
      endpoint,
      { message: content, ...(image && { image: { data: image.data, mediaType: image.mediaType } }) },
      {
        onEvent(event) {
          switch (event.type) {
            case 'text_delta':
              accumulated += event.delta
              updateMessage(assistantId, { content: accumulated })
              break
            case 'tool_start':
              updateMessage(assistantId, { toolStatus: getToolLabel(event.tool) })
              break
            case 'tool_end':
              updateMessage(assistantId, { toolStatus: undefined })
              break
            case 'approval_required':
              useApprovalStore.getState().add(event.approval)
              break
            case 'done':
              useApprovalStore.getState().fetch()
              break
          }
        },
        onError(err) {
          settle()
          const msg = err.message || 'Something went wrong'
          setError(msg)
          // If we never got content, remove the empty placeholder
          if (!accumulated) {
            updateMessage(assistantId, { content: 'Failed to get a response.' })
          }
          setIsStreaming(false)
          setVoiceStatus('idle')
        },
        onDone() {
          settle()
          setIsStreaming(false)
          setVoiceStatus('idle')
        },
      },
      controller.signal,
    )
  }, [addMessage, updateMessage, setVoiceStatus])

  return { sendMessage, cancelStream, isStreaming, error }
}
