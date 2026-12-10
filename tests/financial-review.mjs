import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createServer } from 'vite';

// Load the same implementation as the UI without exporting test-only app APIs.
const cacheDir = await mkdtemp(join(tmpdir(), 'vayrity-financial-test-'));
const vite = await createServer({
  cacheDir,
  server: { middlewareMode: true, ws: false },
  plugins: [{
    name: 'financial-review-exports',
    transform(code, id) {
      if (!id.endsWith('/src/App.jsx')) return;
      return `${code}
        export { buildSavingsProjection, calculateDebtPayoff,
          calculateMinimumPaymentToReduce, calculateMonthlyPlan,
          calculatePortfolioPayoff, calculateTrimSuggestions, getPlannedCategories,
          isInvalidAmount, isInvalidDeadline, normalizeLoadedState };`;
    },
  }],
});
const {
  buildSavingsProjection, calculateDebtPayoff, calculateMinimumPaymentToReduce,
  calculateMonthlyPlan, calculatePortfolioPayoff, calculateTrimSuggestions,
  getPlannedCategories, isInvalidAmount, isInvalidDeadline, normalizeLoadedState,
} = await vite.ssrLoadModule('/src/App.jsx');

const category = (id, name, amount, source) => ({
  id, name, amount, source, type: 'non-essential',
});
const card = { id: 'card', name: 'Card', balance: 1000, interest: 19, minPayment: 50 };
const plan = (remaining, savings, debts = [card]) =>
  calculateMonthlyPlan({ savings, debts, bills: [], budgetCategories: [] }, { remaining });

try {
  await test('Quick Plan spending remainder is replaced by detailed spending', () => {
    const aggregate = category('quick', 'Flexible Spending', 600, 'quick-plan');
    for (const [details, expected] of [[0, 600], [200, 400], [800, 0]]) {
      const [remainder] = getPlannedCategories([aggregate, category('detail', 'Food', details)]);
      assert.equal(remainder.amount, expected);
    }
  });

  await test('Entered savings target drives the projection', () => {
    const result = plan(950, { current: 100, emergencyTarget: 1300 });
    assert.equal(result.effectiveEmergencyTarget, 1300);
    assert.equal(result.savingsProjection.remainingToGoal, 1200);
  });

  await test('Penny allocation conserves both normal and small surpluses', () => {
    const result = plan(950, { current: 100, emergencyTarget: 1300 });
    assert.deepEqual([result.savingsAllocation, result.debtAllocation], [617.5, 332.5]);
    const small = plan(0.01, { current: 0, emergencyTarget: 500 });
    assert.deepEqual([small.savingsAllocation, small.debtAllocation], [0.01, 0]);
  });

  for (const [label, currentSavings, emergencyTarget, funded] of [
    ['absent', 0, '', false],
    ['zero', 0, 0, false],
    ['below target', 100, 500, false],
    ['exactly at target', 500, 500, true],
    ['above target', 600, 500, true],
  ]) {
    await test(`Savings achievement: ${label}`, () => {
      const result = buildSavingsProjection({ currentSavings, emergencyTarget, savingsAllocation: 100 });
      assert.equal(result.status === 'Goal funded', funded);
      assert.equal(result.milestones.length, emergencyTarget > 0 ? 4 : 0);
    });
  }

  await test('A £1,199 deficit survives absent or partial available cuts', () => {
    const totals = { remaining: -1199 };
    const noCuts = calculateTrimSuggestions(totals, []);
    assert.deepEqual([noCuts.remainingGap, noCuts.totalSuggested, noCuts.covered], [1199, 0, false]);
    const partial = calculateTrimSuggestions(totals, [category('food', 'Food', 100)]);
    assert.deepEqual([partial.remainingGap, partial.totalSuggested, partial.covered], [1164, 35, false]);
  });

  await test('Principal reduction starts above estimated monthly interest', () => {
    assert.equal(calculateMinimumPaymentToReduce(12000, 13), 130.01);
    for (const payment of [129.99, 130]) {
      assert.deepEqual(calculateDebtPayoff(12000, 13, payment), { valid: false, reason: 'payment_too_low' });
    }
    assert.equal(calculateDebtPayoff(12000, 13, 130.01).reason, 'too_long');
    assert.equal(calculateDebtPayoff(12000, 13, 250).valid, true);
  });

  await test('Deadline projection calculates the required monthly amount', () => {
    const result = buildSavingsProjection({
      currentSavings: 100, emergencyTarget: 1300, savingsAllocation: 150, timeframeMonths: 6,
    });
    assert.deepEqual([result.requiredMonthlySavings, result.monthlyGap], [200, 50]);
  });

  await test('Break-even without a goal generates no allocation or milestones', () => {
    const result = plan(0, {}, []);
    assert.deepEqual([result.savingsAllocation, result.debtAllocation], [0, 0]);
    assert.deepEqual(result.savingsProjection.milestones, []);
  });

  await test('Custom requires completed positive whole months; No Deadline remains valid', () => {
    for (const timeframeMonths of ['', null, 0, '0', '1.5', '6.', '-3', '9007199254740992']) {
      assert.equal(isInvalidDeadline({ timeframeChoice: 'custom', timeframeMonths }), true);
    }
    for (const timeframeMonths of [3, '6', 12]) {
      assert.equal(isInvalidDeadline({ timeframeChoice: 'custom', timeframeMonths }), false);
    }
    assert.equal(isInvalidDeadline({ timeframeChoice: 'none', timeframeMonths: null }), false);
    assert.equal(normalizeLoadedState({
      savings: { timeframeChoice: 'none', timeframeMonths: 6 },
    }).savings.timeframeMonths, null);
  });

  await test('Legacy name collisions keep their amounts and IDs; only explicit estimates migrate', () => {
    const records = [
      category('custom', 'Flexible Spending', 600),
      category('detail', 'Groceries', 200),
      category('marked', 'My estimate', 1000, 'quick-plan'),
    ];
    const saved = normalizeLoadedState({ budgetCategories: records });
    const planned = getPlannedCategories(saved.budgetCategories);
    assert.deepEqual(planned.map(({ id, source, amount }) => [id, source, amount]), [
      ['custom', 'full-setup', 600], ['detail', 'full-setup', 200], ['marked', 'quick-plan', 200],
    ]);
    const legacy = normalizeLoadedState({ everydaySpending: 350 });
    assert.equal(legacy.budgetCategories[0].amount, 350);
  });

  await test('Incomplete financial drafts are distinct from blank and zero', () => {
    for (const draft of ['-', '.', '-.', '12.', 'x', '1e2', '-1', '1'.repeat(400)]) {
      assert.equal(isInvalidAmount(draft), true, draft);
    }
    assert.equal(calculateDebtPayoff('100', '.', '20').valid, false);
    assert.equal(calculateDebtPayoff('100', '0', '20.').valid, false);
    for (const amount of ['', null, '0', '.5', '12.50', 0, 12.5]) {
      assert.equal(isInvalidAmount(amount), false, String(amount));
    }
  });

  await test('Portfolio rolls freed minimums and publishes no unsupported dates', () => {
    const high = { id: 'high', name: 'High APR', balance: 100, interest: 120, minPayment: 5 };
    const low = { id: 'low', name: 'Other debt', balance: 40, interest: 0, minPayment: 20 };
    const minimums = calculatePortfolioPayoff([high, low]);
    assert.equal(minimums.valid, true);
    assert.equal(minimums.months, 9);
    assert.deepEqual(minimums.monthlySnapshots.slice(0, 3).map(({ totalBalance }) => totalBalance),
      [125, 110.5, 96.55]);

    const accelerated = calculatePortfolioPayoff([high, low], 10);
    assert.equal(accelerated.valid, true);
    assert.equal(accelerated.months, 6);
    assert.deepEqual(accelerated.monthlySnapshots.map(({ totalBalance }) => totalBalance),
      [115, 89.5, 63.45, 34.8, 3.28, 0]);
    assert.equal(accelerated.totalInterest, 38.61);
    assert.deepEqual(accelerated.payoffMoments.map(({ id, month }) => [id, month]), [['low', 2], ['high', 6]]);

    const snowball = calculatePortfolioPayoff([high, low], 10, 'snowball');
    assert.equal(snowball.valid, true);
    assert.equal(snowball.months, 6);
    assert.equal(snowball.totalInterest, 44.71);
    assert.deepEqual(snowball.monthlySnapshots.slice(0, 3).map(({ totalBalance }) => totalBalance),
      [115, 100.5, 75.55]);

    const unsupported = calculatePortfolioPayoff([{ ...high, balance: 1000 }, low], 10);
    assert.equal(unsupported.valid, false);
    assert.equal(unsupported.months, undefined);
    assert.equal(unsupported.payoffMoments, undefined);

    const invalid = calculatePortfolioPayoff([{ ...high, minPayment: '5.' }, low], 10);
    assert.deepEqual(invalid, { valid: false, reason: 'invalid_values' });
  });
} finally {
  await vite.close();
  await rm(cacheDir, { recursive: true, force: true });
}
