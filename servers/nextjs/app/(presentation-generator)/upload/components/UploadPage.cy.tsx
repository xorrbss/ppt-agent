import React from "react";
import { mount } from "cypress/react";
import { Provider } from "react-redux";
import { AppRouterContext } from "next/dist/shared/lib/app-router-context.shared-runtime";
import { NextIntlClientProvider } from "next-intl";

import koMessages from "@/i18n/messages/ko.json";
import { Toaster } from "@/components/ui/sonner";
import { makeStore } from "@/store/store";
import { setPptGenUploadState } from "@/store/slices/presentationGenUpload";
import UploadPage from "./UploadPage";
import { useSupportingFiles } from "./upload-page/useSupportingFiles";

import "@/app/globals.css";

const router = {
  push: () => undefined,
  back: () => undefined,
  forward: () => undefined,
  refresh: () => undefined,
  replace: () => undefined,
  prefetch: () => Promise.resolve(),
};

const ImmediateFileSelectionHarness = () => {
  const { files, filesRef, replaceFiles } = useSupportingFiles();
  const [submittedCount, setSubmittedCount] = React.useState(0);

  return (
    <>
      <button
        type="button"
        data-testid="select-and-submit"
        onClick={() => {
          replaceFiles([
            new File(["pptx"], "source.pptx", {
              type: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            }),
          ]);
          setSubmittedCount(filesRef.current.length);
        }}
      >
        즉시 제출
      </button>
      <span data-testid="rendered-file-count">{files.length}</span>
      <span data-testid="submitted-file-count">{submittedCount}</span>
    </>
  );
};

describe("<UploadPage /> authored-only creation", () => {
  beforeEach(() => {
    cy.clearLocalStorage();
    cy.intercept("GET", "**/api/v1/ppt/authored/styles", {
      statusCode: 200,
      body: [],
    });
    cy.intercept("GET", "**/api/v1/ppt/authored/canvas-capabilities*", {
      statusCode: 200,
      body: {
        a4: { enabled: false, reason: "document_canvas_a4_not_available" },
        sourceContentSvg: {
          enabled: true,
          reason: null,
          canvasSource: "source-manifest",
          inputFormats: ["pptx"],
          productVerified: false,
        },
      },
    }).as("canvasCapabilities");
  });

  it("reveals design options on demand even when no presets are registered", () => {
    mount(
      <NextIntlClientProvider locale="ko" messages={koMessages} timeZone="Asia/Seoul">
        <AppRouterContext.Provider value={router as any}>
          <Provider store={makeStore()}>
            <UploadPage masterFeatureEnabled={false} />
            <Toaster />
          </Provider>
        </AppRouterContext.Provider>
      </NextIntlClientProvider>,
    );

    cy.get('[data-testid="authored-style-section"]').should("not.be.visible");
    cy.get('[data-testid="change-authored-style"]').click();
    cy.get('[data-testid="authored-style-section"]').should("be.visible")
      .and("contain", koMessages.svgTemplatePicker.noBuiltInStyles);
    cy.contains("Template V2").should("not.exist");
    cy.contains("레이아웃 템플릿").should("not.exist");
    cy.get('[data-testid="generate-presentation-button"]').should("be.visible");
  });

  it("keeps the design summary before generation and the reference in the expandable gallery", () => {
    mount(
      <NextIntlClientProvider locale="ko" messages={koMessages} timeZone="Asia/Seoul">
        <AppRouterContext.Provider value={router as any}>
          <Provider store={makeStore()}>
            <UploadPage masterFeatureEnabled={false} />
            <Toaster />
          </Provider>
        </AppRouterContext.Provider>
      </NextIntlClientProvider>,
    );

    cy.get('[data-testid="selected-style-summary"]').then(($summary) => {
      cy.get('[data-testid="generate-presentation-button"]').then(($generate) => {
        expect($summary[0].compareDocumentPosition($generate[0]) & Node.DOCUMENT_POSITION_FOLLOWING).to.be.greaterThan(0);
      });
    });
    cy.get('[data-testid="svg-design-reference"]').should("not.be.visible");
    cy.get('[data-testid="change-authored-style"]').click();
    cy.get('[data-testid="svg-design-reference"]').should("be.visible");
  });

  it("keeps a newly accepted attachment available to an immediate submit", () => {
    mount(<NextIntlClientProvider locale="ko" messages={koMessages} timeZone="Asia/Seoul"><ImmediateFileSelectionHarness /></NextIntlClientProvider>);

    cy.get('[data-testid="select-and-submit"]').click();
    cy.get('[data-testid="submitted-file-count"]').should("have.text", "1");
    cy.get('[data-testid="rendered-file-count"]').should("have.text", "1");
  });

  it("uses original pages and locks the header for a single source PPTX", () => {
    mount(
      <NextIntlClientProvider locale="ko" messages={koMessages} timeZone="Asia/Seoul">
        <AppRouterContext.Provider value={router as any}>
          <Provider store={makeStore()}>
            <UploadPage masterFeatureEnabled />
            <Toaster />
          </Provider>
        </AppRouterContext.Provider>
      </NextIntlClientProvider>,
    );

    cy.get('[data-testid="compose-card"] [data-testid="file-upload-input"]').selectFile({
      contents: Cypress.Buffer.from("pptx"),
      fileName: "source.pptx",
      mimeType: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    });
    cy.get('[data-testid="generation-strategy-selector"]').should("not.exist");

    cy.get('[data-testid="source-content-mode-checkbox"]').should("be.checked");
    cy.get('[data-testid="source-content-selection-summary"]').should("be.visible");
    cy.get('[data-testid="source-page-count"]').should("be.visible");
    cy.get('[data-testid="fixed-header-mode"]').should("exist");
    cy.get("#svg-common-header-mode").should("not.exist");
    cy.get('[data-testid="generate-presentation-button"]').should("be.enabled");
    cy.get('[data-testid="upload-master-selection"]').should("not.exist");
  });

  it("starts without a company standard and discards a stale browser preference", () => {
    cy.window().then((browserWindow) => {
      browserWindow.localStorage.setItem(
        "presenton:authored-master:last-used-id:v1",
        "master:sample-data-insight",
      );
    });

    const store = makeStore();

    mount(
      <NextIntlClientProvider locale="ko" messages={koMessages} timeZone="Asia/Seoul">
        <AppRouterContext.Provider value={router as any}>
          <Provider store={store}>
            <UploadPage masterFeatureEnabled />
            <Toaster />
          </Provider>
        </AppRouterContext.Provider>
      </NextIntlClientProvider>,
    );

    cy.get('[data-testid="upload-master-selection"]')
      .should("contain", koMessages.upload.simplify.companyTemplateDescription)
      .and("not.contain", "데이터 인사이트");
    cy.window().then((browserWindow) => {
      expect(
        browserWindow.localStorage.getItem(
          "presenton:authored-master:last-used-id:v1",
        ),
      ).to.equal(null);
    });
  });
});
