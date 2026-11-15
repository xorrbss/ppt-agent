import React from "react";
import { mount } from "cypress/react";
import { Provider } from "react-redux";
import { NextIntlClientProvider } from "next-intl";

import koMessages from "@/i18n/messages/ko.json";
import { makeStore } from "@/store/store";
import SvgTemplatePicker from "./SvgTemplatePicker";
import SvgDesignReferenceInput from "./SvgDesignReferenceInput";
import type { PresentationConfig } from "../type";

import "@/app/globals.css";

const config = { slides: "8", language: "Korean", prompt: "" } as unknown as PresentationConfig;
const noop = () => undefined;

const withIntl = (node: React.ReactNode) => (
  <NextIntlClientProvider locale="ko" messages={koMessages} timeZone="Asia/Seoul">
    <Provider store={makeStore()}>{node}</Provider>
  </NextIntlClientProvider>
);

describe("<SvgTemplatePicker /> registration entry card", () => {
  beforeEach(() => {
    cy.intercept("GET", "**/api/v1/ppt/svg-templates/v1/availability", { statusCode: 200, body: { enabled: true } });
    cy.intercept("GET", "**/api/v1/ppt/svg-templates/v1", { statusCode: 200, body: { templates: [] } });
  });

  it("starts with a card whose always-visible button reveals the registration form", () => {
    mount(withIntl(<SvgTemplatePicker config={config} onConfigChange={noop} sourceContentMode={false} hasCompanyMaster={false} />));

    cy.get('[data-testid="svg-template-add-card"]').should("be.visible");
    cy.get('[data-testid="svg-template-add-card"]').parent().children().first()
      .should("have.attr", "data-testid", "svg-template-add-card");
    cy.get('[data-testid="svg-template-add-card"]').find("details").should("not.exist");
    cy.get('[data-testid="svg-template-add-form"]').should("not.be.visible");

    cy.get('[data-testid="svg-template-add-toggle"]')
      .should("be.visible")
      .and("have.attr", "aria-expanded", "false")
      .click();

    cy.get('[data-testid="svg-template-add-toggle"]').should("have.attr", "aria-expanded", "true");
    cy.get('[data-testid="svg-template-add-form"]').should("be.visible")
      .and("have.attr", "aria-label", koMessages.svgTemplatePicker.addTemplate);
    cy.get('[data-testid="svg-template-add-form"]').find('input[type="file"]').should("exist");
    cy.get('[data-testid="svg-template-add-form"]').contains("button", koMessages.svgTemplatePicker.startAnalysis)
      .should("be.disabled");

    cy.get('[data-testid="svg-template-add-toggle"]').click();
    cy.get('[data-testid="svg-template-add-form"]').should("not.be.visible");
  });
});

describe("<SvgDesignReferenceInput /> template-in-use reason", () => {
  const reason = koMessages.svgTemplatePicker.templateInUse;

  it("shows the reason when the template pin disables the control", () => {
    mount(withIntl(<SvgDesignReferenceInput config={config} onConfigChange={noop} disabled templateInUse />));
    cy.get('[data-testid="svg-reference-template-in-use"]').should("be.visible").and("have.text", reason);
  });

  it("does not show the reason when only the company standard disables it", () => {
    mount(withIntl(<SvgDesignReferenceInput config={config} onConfigChange={noop} disabled templateInUse={false} />));
    cy.get('[data-testid="svg-reference-template-in-use"]').should("not.exist");
  });

  it("does not show the reason when the control is enabled", () => {
    mount(withIntl(<SvgDesignReferenceInput config={config} onConfigChange={noop} />));
    cy.get('[data-testid="svg-reference-template-in-use"]').should("not.exist");
  });
});
