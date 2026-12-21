import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { ApiError, readContacts, readScope, readToken, readWork } from './api.ts';
import { Workspace, Shell } from './workspace.tsx';
import './styles.css';

function Sales({ token }: { token: string }) {
  const query = useQuery({
    queryKey: ['sales-work'],
    // 端末のオフライン通知にかかわらず、ローカルの閲覧許可を再確認する。
    networkMode: 'always',
    queryFn: async ({ signal }) => {
      const scope = await readScope(token, signal);
      const [work, contacts] = await Promise.all([
        readWork(token, scope, signal),
        readContacts(token, scope, signal),
      ]);
      return { work, contacts };
    },
  });

  const denied = query.error instanceof ApiError && query.error.code === 'denied';
  if (denied) {
    return <Shell><div className="state-panel" role="alert"><h1>この仕事を開けません</h1><p>アクセス権限を確認してください。</p></div></Shell>;
  }
  if (query.isError && !query.data) {
    return <Shell><div className="state-panel" role="alert">
      <h1>仕事を読み込めませんでした</h1>
      <button className="button primary" onClick={() => void query.refetch()}>もう一度読み込む</button>
    </div></Shell>;
  }
  if (!query.data) {
    return <Shell><div className="state-panel" role="status">仕事を読み込んでいます…</div></Shell>;
  }

  const { work, contacts } = query.data;
  return <Workspace
    key={`${work.scope.business_id}/${work.scope.work_id}`}
    token={token}
    work={work}
    contacts={contacts}
    activity={query.isFetching ? 'refreshing' : query.isError ? 'unavailable' : undefined}
    reload={() => query.refetch()}
  />;
}

function Session({ token }: { token: string }) {
  const [client] = useState(() => new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false } },
  }));

  return <QueryClientProvider client={client}><Sales token={token} /></QueryClientProvider>;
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
    return <Shell><div className="state-panel" role="status"><h1>この仕事を開く</h1><p>許可された営業デスクのリンクから開いてください。</p></div></Shell>;
  }
  return <Session key={token} token={token} />;
}

const initialToken = readToken(window);
createRoot(document.getElementById('root')!).render(<App initialToken={initialToken} />);
