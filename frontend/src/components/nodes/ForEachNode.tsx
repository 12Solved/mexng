import { Fragment, useContext } from 'react';
import { Handle, Position, NodeResizer, useReactFlow, type NodeProps } from '@xyflow/react';
import { FALLBACK_COLORS, DropTargetContext } from '../../types/workflowEditor';
import type { AnyFlowNode, ForeachFlowNode } from '../../types/workflowEditor';
import {
  relayoutForeachTree,
  getLaneCount,
  getLaneOf,
  FOREACH_HEADER_H,
  FOREACH_TOP_PAD,
  DEFAULT_STEP_HEIGHT,
  LANE_GAP_X,
} from '../../utils/workflowUtils';

const ForEachNode = ({ id, data, selected }: NodeProps<ForeachFlowNode>) => {
  const colors = data.meta?.colors ?? FALLBACK_COLORS;
  const config = data.config as { collection?: string; item?: string };
  const isDark = document.documentElement.classList.contains('dark');
  const isDropTarget = useContext(DropTargetContext) === id;
  const { setNodes } = useReactFlow<AnyFlowNode>();
  const laneLayout = data.laneLayout ?? [];

  const addLane = (): void => {
    setNodes((nds) => relayoutForeachTree(nds.map((n) =>
      n.id === id ? { ...n, data: { ...n.data, lanes: getLaneCount(n) + 1 } } : n,
    )));
  };

  // Only offered for empty lanes; later lanes shift down by one.
  const removeLane = (lane: number): void => {
    setNodes((nds) => {
      const self = nds.find((n) => n.id === id);
      if (!self) return nds;
      const laneCount = getLaneCount(self);
      return relayoutForeachTree(nds.map((n) => {
        if (n.id === id) return { ...n, data: { ...n.data, lanes: laneCount - 1 } };
        if (n.parentId !== id) return n;
        const nLane = getLaneOf(n, laneCount);
        return nLane > lane ? { ...n, data: { ...n.data, lane: nLane - 1 } } : n;
      }));
    });
  };

  return (
    <div
      className="rounded-xl w-full h-full box-border relative"
      style={{
        border: `2px dashed ${isDropTarget ? '#22c55e' : selected ? (isDark ? '#f1f5f9' : '#111827') : colors.border}`,
        background: isDropTarget
          ? (isDark ? 'rgba(34,197,94,0.18)' : 'rgba(34,197,94,0.10)')
          : (isDark ? 'rgba(139,92,246,0.08)' : 'rgba(139,92,246,0.04)'),
        boxShadow: isDropTarget ? '0 0 0 2px #22c55e' : selected ? `0 0 0 2px ${isDark ? '#f1f5f9' : '#111827'}` : undefined,
      }}
    >
      <NodeResizer
        minWidth={280}
        minHeight={160}
        isVisible={selected}
        lineStyle={{ border: '1.5px solid #8b5cf6' }}
        handleStyle={{ width: 8, height: 8, borderRadius: 2, background: '#8b5cf6' }}
      />
      <Handle type="target" position={Position.Top} />
      <div
        className="foreach-node flex items-center gap-2 px-3 py-1.5 rounded-t-[10px]"
        style={{
          '--step-border': colors.border,
          '--step-bg': colors.bg,
          '--step-text': colors.text,
          borderBottom: '1px dashed',
        } as React.CSSProperties}
      >
        <span className="font-semibold text-[13px]">For Each</span>
        {config.collection && (
          <span className="text-[11px] text-gray-400">
            {config.collection}
          </span>
        )}
        {data.user_comment && (
          <span className="text-[10px] italic text-gray-400 dark:text-slate-500 border-l border-gray-300 dark:border-slate-600 pl-1.5 max-w-[120px] truncate">
            {String(data.user_comment)}
          </span>
        )}
        <button
          type="button"
          onClick={addLane}
          title="Add a lane. Lanes run one after another, left to right: each lane goes through every item before the next lane starts. A filter in one lane doesn't stop the others, but variables set in one lane are still set in the lanes after it, and an error in a lane stops the lanes after it."
          className="nodrag ml-auto text-[11px] px-1.5 py-0.5 rounded border border-dashed border-gray-300 dark:border-slate-600 text-gray-500 dark:text-slate-400 hover:text-gray-800 dark:hover:text-slate-200 bg-transparent cursor-pointer"
        >
          + Lane
        </button>
      </div>

      {laneLayout.map((lane, i) => (
        <Fragment key={i}>
          {i > 0 && (
            <div
              className="absolute border-l border-dashed border-violet-300 dark:border-violet-700 pointer-events-none"
              style={{ left: lane.x - LANE_GAP_X / 2, top: FOREACH_HEADER_H, bottom: 8 }}
            />
          )}
          {lane.stepCount === 0 && (
            <div
              className="absolute flex items-center justify-center gap-2 rounded-lg border border-dashed border-gray-300 dark:border-slate-600 text-[11px] text-gray-400 dark:text-slate-500"
              style={{ left: lane.x, top: FOREACH_HEADER_H + FOREACH_TOP_PAD, width: lane.width, height: DEFAULT_STEP_HEIGHT }}
            >
              Drop steps here
              <button
                type="button"
                onClick={() => removeLane(i)}
                title="Remove this lane"
                className="nodrag text-gray-400 hover:text-red-500 bg-transparent border-none cursor-pointer text-sm leading-none"
              >
                ×
              </button>
            </div>
          )}
        </Fragment>
      ))}

      <Handle type="source" position={Position.Bottom} />
    </div>
  );
};

export default ForEachNode;
