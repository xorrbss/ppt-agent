/**
 * A request the server answered with an error. The conversation hook renders
 * its message in the surface's alert, so callers that only need the display
 * (the composer) handle it once and do not rethrow.
 */
export class ConversationRequestError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ConversationRequestError";
  }
}
