// 只声明用到的那几样（NOTICE.md）。
declare module "@/vendor/openuu/transport.js" {
  export type Telemetry = { mode: string; p2pActive: boolean; rttMs: number };
  export class OpenUUHybridClient {
    constructor(callbacks: {
      onStep?: (step: string) => void;
      onControlEvent?: (event: Record<string, unknown> & { type: string }) => void;
      onVideoFrame?: (codec: number, flags: number, windowId: number, at: number, width: number, height: number, payload: Uint8Array) => void;
      onAudioFrame?: (codec: number, flags: number, channels: number, rate: number, at: number, payload: Uint8Array) => void;
      onTelemetry?: (now: Telemetry) => void;
      onTransportUpgraded?: () => void;
      onRelayFallback?: () => void;
      onDisconnected?: (reason?: string) => void;
    });
    connect(options: { ticket: string; pin: string; relayUrl: string; relayAuthToken: string }): Promise<{ helloAck: { os?: string } }>;
    sendControl(message: Record<string, unknown>): void;
    sendFileTransfer(id: string, path: string, bytes: Uint8Array, offset: number, total: number): Promise<void>;
    /** 走着中转时再试一次直连。 */
    retryDirect(): void;
    /** 走中转、走直连各多少字节，升到直连几次。 */
    usage?: { relay: number; direct: number; switches: number };
    close(notify?: boolean): void;
  }
}
declare module "@/vendor/openuu/media.js" {
  export function probeHevcWebCodecsSupport(): Promise<boolean>;
  export class WindowVideoDecoder {
    constructor(
      windowId: number,
      onFrame: (windowId: number, frame: VideoFrame, meta: { logicalWidth: number; logicalHeight: number; width: number; height: number }) => void,
      onNeedKeyframe: (windowId: number) => void,
      onHevcUnsupported?: () => void,
    );
    decodePacket(codec: number, flags: number, at: number, width: number, height: number, payload: Uint8Array): void;
    close(): void;
  }
}
declare module "@/vendor/openuu/keymap.js" {
  export const CODE_TO_MAC_KEYCODE: Record<string, number>;
  export function createImeInputController(
    input: HTMLTextAreaElement,
    options: { isActive: () => boolean; onTextCommit: (text: string) => void; onKeyTap: (keyCode: number) => void },
  ): { destroy?: () => void };
}
