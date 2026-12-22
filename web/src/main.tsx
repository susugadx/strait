import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { ApiError, readContacts, readContext, readToken, readWork } from './api.ts';
import { Workspace, Shell } from './workspace.tsx';
import { SheetWorkspace } from './sheet-workspace.tsx';
import './styles.css';

function Desk({ token }: { token: string }) {
  const query = useQuery({
    queryKey: ['work'],
    // 端末のオフライン通知にかかわらず、ローカルの閲覧許可を再確認する。
    networkMode: 'always',
    queryFn: async ({ signal }) => {
      const { scope, researchDemo } = await readContext(token, signal);
      if (scope.purpose !== 'sales') return { sheet: await readWork(token, scope, signal) };
      const [work, contacts] = await Promise.all([
        readWork(token, scope, signal),
        readContacts(token, scope, signal),
      ]);
      return { work, contacts, researchDemo };
    },
  });

  const purpose = query.isError ? undefined : query.data?.sheet?.scope.purpose ?? query.data?.work?.scope.purpose;
  useEffect(() => {
    const titles = { acquisition: '自社集客', client_operations: '顧客運用', sales: '営業先の比較' };
    document.title = (purpose ? titles[purpose] : '仕事を開く') + ' | Strait';
    return () => { document.title = '仕事を開く | Strait'; };
  }, [purpose]);

  const denied = query.error instanceof ApiError && query.error.code === 'denied';
  if (denied) {
    return <Shell title="仕事を開く"><div className="state-panel" role="alert"><h1>この仕事を開けません</h1><p>アクセス権限を確認してください。</p></div></Shell>;
  }
  if (query.isError && !query.data) {
    return <Shell title="仕事を開く"><div className="state-panel" role="alert">
      <h1>仕事を読み込めませんでした</h1>
      <button className="button primary" onClick={() => void query.refetch()}>もう一度読み込む</button>
    </div></Shell>;
  }
  if (!query.data) {
    return <Shell title="仕事を開く"><div className="state-panel" role="status">仕事を読み込んでいます…</div></Shell>;
  }

  const { work, contacts, sheet } = query.data;
  const scope = (sheet ?? work).scope;
  const key = `${scope.business_id}/${scope.purpose}/${scope.work_id}`;
  const activity = query.isFetching ? 'refreshing' : query.isError ? 'unavailable' : undefined;
  const reload = () => query.refetch();
  return sheet
    ? <SheetWorkspace key={key} token={token} work={sheet} activity={activity} reload={reload} />
    : <Workspace key={key} token={token} researchDemo={query.data.researchDemo === true} work={work} contacts={contacts} activity={activity} reload={reload} />;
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
