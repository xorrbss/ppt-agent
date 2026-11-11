import React from "react";
import { NextIntlClientProvider } from "next-intl";

import { CanonicalWorkspaceChatPanel } from "@/app/(presentation-generator)/presentation/workspace/CanonicalWorkspaceChatPanel";
import type { WorkspaceCommandDispatcher } from "@/app/(presentation-generator)/presentation/workspace/types";
import enMessages from "@/i18n/messages/en.json";

const presentationId = "11111111-1111-4111-8111-111111111111";
const command = "Canonical live edit [live-success] [live-backfill]";
let backend = "http://127.0.0.1:8765";
let requested = false;

function selectLiveBackend() {
  cy.window().then((window) => {
    const url = new URL(window.location.href);
    url.searchParams.set("fastapiUrl", backend);
    window.history.replaceState({}, "", url);
  });
}

describe("CanonicalWorkspaceChatPanel with live FastAPI", () => {
  before(() => {
    cy.env(["WORKSPACE_LIVE_BACKEND"]).then((environment) => {
      if (!environment.WORKSPACE_LIVE_BACKEND) return;
      requested = true;
      backend = String(environment.WORKSPACE_LIVE_BACKEND);
      cy.request(`${backend}/__test__/health`).its("body.ready").should("equal", true);
    });
  });

  beforeEach(function () {
    if (!requested) {
      this.skip();
      return;
    }
    selectLiveBackend();
  });

  afterEach(() => {
    if (requested) cy.request({ method: "POST", url: `${backend}/__test__/release`, failOnStatusCode: false });
  });

  // The harness seeds an svg deck. svg decks are intentionally not chat-editable
  // today (`can_edit` is false for driver `svg-v1`), so this spec asserts that
  // contract. The presentation.edit success turn and the slide.delete approval
  // flow (Approve button) need a chat-editable deck: no svg-supported operation
  // path reaches the approval state machine, so those assertions return with svg
  // chat editing (docs/authored-removal-design-20261105.md section 7, item 2).
  it("creates the conversation for an svg deck, which is not chat-editable: the composer is disabled and messages are rejected with 409 presentation_not_editable", () => {
    const root = `${backend}/api/v1/ppt/conversations`;
    let dispatcher: WorkspaceCommandDispatcher | null = null;
    let conversationId = "";
    cy.intercept("POST", root).as("createConversation");
    cy.intercept("POST", `${root}/*/messages`).as("sendMessage");
    cy.intercept("GET", `${root}/*/timeline*`).as("timeline");
    cy.mount(
      <NextIntlClientProvider locale="en" messages={enMessages} timeZone="UTC">
        <div style={{ height: "720px", width: "460px" }}>
          <CanonicalWorkspaceChatPanel
            presentationId={presentationId}
            currentSlide={0}
            onCommandDispatcherReady={(next) => { dispatcher = next; }}
          />
        </div>
      </NextIntlClientProvider>,
    );
    cy.wait("@createConversation").then(({ response }) => {
      expect(response?.statusCode).to.equal(200);
      conversationId = String(response?.body.id ?? "");
      expect(conversationId).to.match(/^[0-9a-f-]{36}$/u);
      expect(response?.body.capability.driver_id).to.equal("svg-v1");
      expect(response?.body.capability.can_edit).to.equal(false);
    });

    // The server capability disables the composer and explains why.
    cy.get('[data-testid="conversation-not-editable"]').should(
      "contain.text",
      "This presentation does not support chat editing yet.",
    );
    cy.get('[data-testid="conversation-composer"]').should("be.disabled");
    cy.get('button[type="submit"]').should("be.disabled");

    // The timeline loads for the conversation.
    cy.wait("@timeline");
    cy.then(() => cy.request(`${root}/${conversationId}/timeline`)).then(({ status, body }) => {
      expect(status).to.equal(200);
      expect(body.conversation_id).to.equal(conversationId);
      expect(body.items).to.be.an("array");
    });

    // A message sent through the API is refused with the error envelope.
    cy.then(() =>
      cy.request({
        method: "POST",
        url: `${root}/${conversationId}/messages`,
        body: { content: command, idempotency_key: "canonical-live-api-refusal" },
        failOnStatusCode: false,
      }),
    ).then(({ status, body }) => {
      expect(status).to.equal(409);
      expect(body.detail).to.equal("presentation_not_editable");
      expect(body.error.code).to.equal("presentation_not_editable");
      expect(body.error.safe_message).to.equal("This presentation does not support chat editing yet.");
    });

    // The same refusal applies to a destructive command through the dispatcher.
    // The dispatcher keeps rejecting for its awaiting callers (the page remake
    // flow reports failure from it), so this caller observes the rejection.
    let dispatchRefusal: { code?: string } | null = null;
    cy.then(() => {
      expect(dispatcher).to.be.a("function");
      void dispatcher!("Delete this slide [canonical-approval]", {
        commandType: "slide.delete",
        context: { slide_index: 0, source: "canonical-live" },
      }).catch((error: { code?: string }) => {
        dispatchRefusal = error;
      });
    });
    cy.wait("@sendMessage").then(({ request, response }) => {
      expect(request.body).to.deep.include({
        command_type: "slide.delete",
        operation_context: { slide_index: 0, source: "canonical-live" },
      });
      expect(response?.statusCode).to.equal(409);
      expect(response?.body.error.code).to.equal("presentation_not_editable");
    });
    // The rejection settles after the response; retry until the caller saw it.
    cy.wrap(null).should(() => {
      expect(dispatchRefusal?.code).to.equal("presentation_not_editable");
    });
    // The refusal is rendered once, in the alert, and nothing is rethrown.
    cy.get('[role="alert"]').should("contain.text", "This presentation does not support chat editing yet.");
  });
});
