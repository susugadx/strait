import { useEffect, useState, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { ApiError, readContacts, readContext, readToken, readWork } from './api.ts';
import { Workspace, Shell } from './workspace.tsx';
import { SheetWorkspace } from './sheet-workspace.tsx';
import { ReadDenied } from './read-access.ts';
import { readIdeas } from './ideas.ts';
import { IdeaWorkspace } from './idea-workspace.tsx';
import { SelectionDesk } from './selection-desk.tsx';
import './styles.css';

const titles = { acquisition: '自社集客', client_operations: '顧客運用', sales: '営業先の比較', exploration: '事業案の比較' };

function DeniedWork() {
  return <Shell title="仕事を開く"><div className="state-panel" role="alert"><h1>この仕事を開けません</h1><p>アクセス権限を確認してください。</p></div></Shell>;
}

// 接続と仕事の組ごとに保持する。拒否より前に開始した再読が成功しても表示を戻さない。
function OpenWork({ children, purpose }: { children: ReactNode; purpose?: keyof typeof titles }) {
  const [denied, setDenied] = useState(false);
  useEffect(() => {
    document.title = (!denied && purpose ? titles[purpose] : '仕事を開く') + ' | Strait';
    return () => { document.title = '仕事を開く | Strait'; };
  }, [denied, purpose]);

  if (denied) return <DeniedWork />;
  return <ReadDenied.Provider value={() => setDenied(true)}>{children}</ReadDenied.Provider>;
}

function Desk({ token }: { token: string }) {
  const query = useQuery({
    queryKey: ['work'],
    // 端末のオフライン通知にかかわらず、ローカルの閲覧許可を再確認する。
    networkMode: 'always',
    queryFn: async ({ signal }) => {
      const { scope, researchDemo, selectionDemo } = await readContext(token, signal);
      if (scope.purpose === 'exploration') return { ideas: await readIdeas(token, scope, signal) };
      if (scope.purpose !== 'sales') return { sheet: await readWork(token, scope, signal) };
      if (selectionDemo) return { selection: scope };
      const [work, contacts] = await Promise.all([
        readWork(token, scope, signal),
        readContacts(token, scope, signal),
      ]);
      return { work, contacts, researchDemo };
    },
  });

  const purpose = query.isError ? undefined : query.data?.ideas?.scope.purpose
    ?? query.data?.sheet?.scope.purpose ?? query.data?.work?.scope.purpose ?? query.data?.selection?.purpose;
  const denied = query.error instanceof ApiError && query.error.code === 'denied';
  if (denied) return <DeniedWork />;
  if (query.isError && !query.data) {
    return <Shell title="仕事を開く"><div className="state-panel" role="alert">
      <h1>仕事を読み込めませんでした</h1>
      <button className="button primary" onClick={() => void query.refetch()}>もう一度読み込む</button>
    </div></Shell>;
  }
  if (!query.data) {
    return <Shell title="仕事を開く"><div className="state-panel" role="status">仕事を読み込んでいます…</div></Shell>;
  }

  const { work, contacts, sheet, ideas, selection } = query.data;
  if (selection) {
    return <OpenWork key={`selection/${selection.business_id}/${selection.work_id}`} purpose={purpose}>
      <SelectionDesk token={token} scope={selection} />
    </OpenWork>;
  }
  const scope = (ideas ?? sheet ?? work).scope;
  const key = `${scope.business_id}/${scope.purpose}/${scope.work_id}`;
  const activity = query.isFetching ? 'refreshing' : query.isError ? 'unavailable' : undefined;
  const reload = () => query.refetch();
  if (ideas) {
    return <OpenWork key={key} purpose={purpose}>
      <IdeaWorkspace token={token} work={ideas} activity={activity} reload={async () => {
        const result = await reload();
        return result.isSuccess ? result.data.ideas : undefined;
      }} />
    </OpenWork>;
  }
  return <OpenWork key={key} purpose={purpose}>
    {sheet
      ? <SheetWorkspace token={token} work={sheet} activity={activity} reload={reload} />
      : <Workspace token={token} researchDemo={query.data.researchDemo === true} work={work} contacts={contacts} activity={activity} reload={reload} />}
  </OpenWork>;
}

function Session({ token }: { token: string }) {
  const [client] = useState(() => new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false } },
  }));

  return <QueryClientProvider client={client}><Desk token={token} /></QueryClientProvider>;
}

function App({ initialToken }: { initialToken: string | null }) {
  const [token, setToken] = useState(initialToken);
  useEffect(() => {
    function changeToken() {
      setToken(readToken(window));
    }
    window.addEventListener('hashchange', changeToken);
    return () => window.removeEventListener('hashchange', changeToken);
  }, []);

  if (!token) {
    return <Shell title="仕事を開く"><div className="state-panel" role="status"><h1>この仕事を開く</h1><p>許可された一時リンクから開いてください。</p></div></Shell>;
  }
  return <Session key={token} token={token} />;
}

const initialToken = readToken(window);
createRoot(document.getElementById('root')!).render(<App initialToken={initialToken} />);
