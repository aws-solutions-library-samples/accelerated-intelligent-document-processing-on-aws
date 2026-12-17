// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
//
// Entry point. Loads ./runtime-config.json before anything that reads a
// stack-specific value is evaluated: those modules are reached only through
// ./main, which is imported after the config resolves.
import { loadRuntimeConfig } from './runtime-config';

const renderLoadError = (err: unknown): void => {
  const root = document.getElementById('root');
  if (!root) return;
  const box = document.createElement('div');
  box.setAttribute('role', 'alert');
  box.style.cssText = 'font-family: sans-serif; max-width: 40rem; margin: 4rem auto; padding: 0 1rem;';
  const h = document.createElement('h1');
  h.textContent = 'The web UI could not load its configuration';
  const p = document.createElement('p');
  p.textContent =
    'runtime-config.json is missing or invalid. If the stack was just deployed or updated, reload in a minute; otherwise ask the administrator to check the WebUI deployment.';
  const d = document.createElement('pre');
  d.textContent = err instanceof Error ? err.message : String(err);
  box.append(h, p, d);
  root.replaceChildren(box);
};

loadRuntimeConfig()
  .then(() => import('./main'))
  .catch(renderLoadError);
