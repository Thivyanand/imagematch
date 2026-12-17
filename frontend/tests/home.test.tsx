import React from "react";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import Home from "../app/page";

describe("homepage", () => { it("renders the comparison workspace", () => { render(<Home />); expect(screen.getByText("Same image?")).toBeInTheDocument(); expect(screen.getAllByText("Drop an image here")).toHaveLength(2); expect(screen.getByRole("button", { name: /compare images/i })).toBeDisabled(); }); });
