import { Alert } from "antd";
import { Component, type ReactNode } from "react";

/** Keeps a part that cannot be drawn to itself, and tries again when its value changes. */
export class Boundary extends Component<{ name: string; value: unknown; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidUpdate(previous: { value: unknown }) {
    if (this.state.failed && previous.value !== this.props.value) this.setState({ failed: false });
  }

  render() {
    return this.state.failed
      ? <Alert type="error" message={`${this.props.name} could not be displayed`} description="The rest of this conversation still works." />
      : this.props.children;
  }
}
